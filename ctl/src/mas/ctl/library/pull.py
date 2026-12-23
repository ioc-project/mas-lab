#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Resolve + fetch into the cache. Shared by mas-ctl library and session start."""

from __future__ import annotations

import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from mas.ctl.library.store import ArtifactStore
from mas.runtime.catalog.config import enforce_allow_lists
from mas.runtime.catalog.contract import BUNDLE_PATH, CatalogSource
from mas.runtime.catalog.digest import bundle_digest, parse_digest, sha256_bytes
from mas.runtime.catalog.errors import CatalogError, DigestMismatch, NotFound, PathUnsafe, Unavailable
from mas.runtime.catalog.paths import check_manifest_paths, resolve_under
from mas.runtime.catalog.plugins import (
    artifact_format,
    artifact_verifier,
    bundle_codec,
    catalog_source,
    default_codec_for,
    default_format_for,
)
from mas.runtime.catalog.refresh import should_refresh
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, Resolved


def resolve_entry(config: LibraryConfig, kind: str, name: str, selector: Selector, **source_kwargs: object) -> Resolved:
    if kind not in config.kinds:
        raise NotFound(f"library {config.id!r} does not offer kind {kind!r}")
    if config.entries != ("*",) and name not in config.entries:
        raise NotFound(f"library {config.id!r} does not allow entry {name!r}")
    source = catalog_source(config, **source_kwargs)
    resolved = source.resolve(kind, name, selector)
    enforce_allow_lists(config, resolved)
    if config.trust.require_digest and not resolved.digest:
        raise DigestMismatch(
            f"library {config.id!r} {kind} {name!r} has no digest and trust.require_digest is set; pin sha256:<hex>"
        )
    if resolved.trust.level.value == "unverified" and not config.trust.allow_unverified:
        raise NotFound(f"library {config.id!r} {kind} {name!r} is unverified; set trust.allow_unverified to accept it")
    return resolved


def cached_tree(store: ArtifactStore, config: LibraryConfig, kind: str, name: str, digest: str) -> Path | None:
    """Return the cached tree when the digest is present and still matches."""
    if not digest:
        return None
    try:
        return store.get(config.id, kind, name, digest)
    except DigestMismatch:
        return None


def resolve_and_materialise(
    config: LibraryConfig,
    kind: str,
    name: str,
    selector: Selector,
    store: ArtifactStore,
    *,
    digest: str = "",
    version: str = "",
    locked: bool = False,
    offline: bool = False,
    now: float | None = None,
    cached_at: float | None = None,
    **source_kwargs: object,
) -> tuple[Resolved, Path]:
    """Use the cache when a lock (or ``never``) says so; otherwise resolve and pull.

    *now* is seconds since epoch. Tests pass a fake clock. A locked run never
    contacts the source when the digest is already in the cache.
    """
    clock = time.time() if now is None else now
    refresh = should_refresh(
        config.refresh,
        now=clock,
        cached_at=cached_at,
        locked=locked or offline,
    )
    if digest and not refresh:
        hit = cached_tree(store, config, kind, name, digest)
        if hit is not None:
            return (
                Resolved(
                    name=name,
                    kind=kind,
                    version=version,
                    digest=parse_digest(digest),
                    source_id=config.id,
                    selector=str(selector),
                ),
                hit,
            )
        if offline:
            raise Unavailable(
                f"library {config.id!r} {kind} {name!r} is not in the cache; run mas-ctl library pull while online"
            )
    if offline and not digest:
        raise Unavailable(
            f"library {config.id!r} {kind} {name!r} has no lock digest; run mas-ctl library pull while online"
        )
    use_selector = selector
    if digest and (locked or offline):
        try:
            use_selector = Selector.parse(digest)
        except ValueError:
            use_selector = selector
    resolved = resolve_entry(config, kind, name, use_selector, **source_kwargs)
    path = pull_entry(config, resolved, store, **source_kwargs)
    return resolved, path


def pull_entry(
    config: LibraryConfig,
    resolved: Resolved,
    store: ArtifactStore,
    **source_kwargs: object,
) -> Path:
    digest = parse_digest(resolved.digest) if resolved.digest else ""
    if digest:
        store.pin(digest)
        cached = store.get(config.id, resolved.kind, resolved.name, digest)
        if cached is not None:
            return cached
    source = catalog_source(config, **source_kwargs)
    codec_name = default_codec_for(config.codec)
    fmt_name = default_format_for(resolved.kind, config.format)
    tmp = Path(tempfile.mkdtemp(prefix="mas-artifact-"))
    try:
        codec = bundle_codec(codec_name)
        if codec_name == "tree":
            _fetch_tree(source, resolved, tmp, max_file_bytes=config.trust.max_file_bytes)
        else:
            blob = source.fetch(resolved, BUNDLE_PATH)
            if config.trust.max_bundle_bytes and len(blob) > config.trust.max_bundle_bytes:
                raise PathUnsafe(f"bundle for {resolved.name!r} is larger than {config.trust.max_bundle_bytes} bytes")
            codec.unpack(
                blob,
                tmp,
                max_file_bytes=config.trust.max_file_bytes,
                max_bundle_bytes=config.trust.max_bundle_bytes,
                max_files=config.trust.max_files,
            )
        computed = bundle_digest(tmp)
        if digest and computed != digest:
            raise DigestMismatch(
                f"library {config.id!r} {resolved.kind} {resolved.name!r}: computed {computed}, source said {digest}"
            )
        if not digest:
            digest = computed
            resolved = Resolved(
                name=resolved.name,
                kind=resolved.kind,
                version=resolved.version,
                digest=digest,
                files=resolved.files,
                etag=resolved.etag,
                source_id=resolved.source_id or config.id,
                selector=resolved.selector,
                uri=resolved.uri,
                trust=resolved.trust,
            )
        for name in config.verify:
            artifact_verifier(name).verify(resolved, tmp)
        if fmt_name:
            info = artifact_format(fmt_name).inspect(tmp)
            if info.name and info.name != resolved.name:
                raise NotFound(
                    f"library {config.id!r}: frontmatter name {info.name!r} does not match entry {resolved.name!r}"
                )
        return store.put(config.id, resolved.kind, resolved.name, digest, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fetch_tree(source: CatalogSource, resolved: Resolved, dest: Path, *, max_file_bytes: int) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    paths = [item.path for item in resolved.files]
    if not paths:
        raise NotFound(f"{resolved.name!r} has no files")
    check_manifest_paths(paths)
    for item in resolved.files:
        data = source.fetch(resolved, item.path)
        if len(data) > max_file_bytes:
            raise PathUnsafe(f"file {item.path!r} is larger than {max_file_bytes} bytes")
        if item.size and len(data) != item.size:
            raise DigestMismatch(f"file {item.path!r} is {len(data)} bytes, source said {item.size}")
        if item.digest and sha256_bytes(data) != item.digest:
            raise DigestMismatch(f"file {item.path!r} digest does not match the catalog")
        target = resolve_under(dest, item.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if item.executable:
            target.chmod(0o755)


@dataclass(frozen=True)
class MaterialisedArtifact:
    """A tree ctl already pulled. The skill plugin registers from this, and does not fetch."""

    root: Path
    name: str
    digest: str
    version: str
    library_id: str
    allow_scripts: bool
    kind: str = "skill"


def materialise_refs(
    refs: list[str],
    configs: list[LibraryConfig],
    *,
    kind: str = "skill",
    cache_dir: Path | None = None,
    workspace: Path | None = None,
) -> list[MaterialisedArtifact]:
    """Pull each ``@source/name@selector`` into the cache. Session start and ``mas-ctl library`` share this."""
    from mas.ctl.library.lock import lock_path, read_lock
    from mas.runtime.catalog.ref import parse_ref

    by_id = {config.id: config for config in configs}
    lock = read_lock(lock_path(workspace)) if workspace is not None else None
    out: list[MaterialisedArtifact] = []
    for raw in refs:
        text = str(raw).strip()
        if not text.startswith("@"):
            continue
        ref = parse_ref(text)
        if not ref.source:
            raise ValueError(f"{text}: write @source/name")
        config = by_id.get(ref.source)
        if config is None:
            raise ValueError(
                f"unknown artifact library {ref.source!r} for {text}; declare it in an ArtifactLibraryRegistry"
            )
        selector = ref.selector
        pinned = lock.find(config.id, kind, ref.name, str(selector)) if lock is not None else None
        store = ArtifactStore(
            Path(config.cache_dir) if config.cache_dir else Path(cache_dir or ".") / "artifacts",
            max_bytes=config.cache_max_bytes,
        )
        try:
            resolved, root = resolve_and_materialise(
                config,
                kind,
                ref.name,
                selector,
                store,
                digest=pinned.digest if pinned is not None else "",
                version=pinned.version if pinned is not None else "",
                locked=pinned is not None,
                offline=config.refresh.mode == "never",
            )
        except CatalogError as exc:
            raise ValueError(str(exc)) from exc
        out.append(
            MaterialisedArtifact(
                root=root,
                name=ref.name,
                digest=resolved.digest,
                version=resolved.version,
                library_id=config.id,
                allow_scripts=config.trust.allow_scripts,
                kind=kind,
            )
        )
    return out
