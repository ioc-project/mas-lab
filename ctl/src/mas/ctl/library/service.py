#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Resolve infra libraries, reveal auth, pull into the cache, update the lock."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mas.ctl.library.lock import ArtifactLock, LockEntry, lock_path, read_lock, write_lock
from mas.ctl.library.pull import pull_entry, resolve_entry
from mas.ctl.library.store import ArtifactStore
from mas.ctl.workspace.config import WorkspaceConfig
from mas.runtime.catalog.config import library_from_row
from mas.runtime.catalog.ref import parse_ref
from mas.runtime.catalog.types import LibraryConfig, Resolved
from mas.runtime.secrets.ref import parse_secret_ref_optional
from mas.runtime.secrets.transport import reveal_headers_for
from mas.runtime.xdg import mas_cache_root, mas_user_config_file


def artifact_cache_root(cache_dir: Path | None = None) -> Path:
    return Path(cache_dir or mas_cache_root()) / "artifacts"


def configs_from_infra(
    libraries: dict[str, dict[str, Any]] | list[dict[str, Any]],
    *,
    offline: bool = False,
) -> list[LibraryConfig]:
    rows = list(libraries.values()) if isinstance(libraries, dict) else list(libraries)
    out: list[LibraryConfig] = []
    for row in rows:
        headers: dict[str, str] = {}
        auth = row.get("auth")
        url = str(row.get("url") or "https://example.invalid")
        if auth is not None:
            ref = parse_secret_ref_optional(auth, field="auth")
            if ref is not None:
                headers = reveal_headers_for(url, {"Authorization": ref}, what="artifact library")
        config = library_from_row(row, headers=headers)
        if offline:
            from mas.runtime.catalog.types import RefreshPolicy

            config = replace(
                config,
                refresh=RefreshPolicy(
                    mode="never",
                    ttl_seconds=config.refresh.ttl_seconds,
                    stale_if_error=config.refresh.stale_if_error,
                ),
            )
        out.append(config)
    return out


def lock_workspace_root(workspace: WorkspaceConfig) -> Path:
    """``mas.lock.yaml`` lives beside the project workspace, never the user config.

    ``WorkspaceConfig.load()`` falls back to ``$XDG_CONFIG_HOME/mas/config.yaml``
    when no project file is found. Pins belong to a project, so that fallback
    is treated as "no workspace" and the lock is written in the current
    directory.
    """
    config_path = workspace.config_path
    if workspace.found and config_path is not None and config_path.resolve() != mas_user_config_file().resolve():
        return workspace.root or Path.cwd()
    return Path.cwd()


def store_for(config: LibraryConfig, cache_dir: Path | None = None) -> ArtifactStore:
    root = Path(config.cache_dir) if config.cache_dir else artifact_cache_root(cache_dir)
    return ArtifactStore(root, max_bytes=config.cache_max_bytes)


def resolve_and_pull(
    config: LibraryConfig,
    kind: str,
    name: str,
    selector_text: str,
    *,
    cache_dir: Path | None = None,
    lock: ArtifactLock | None = None,
) -> tuple[Resolved, Path]:
    from mas.runtime.catalog.selector import Selector

    selector = Selector.parse(selector_text) if selector_text else Selector.latest()
    if lock is not None:
        pinned = lock.find(config.id, kind, name, str(selector))
        if pinned is not None:
            if pinned.version:
                try:
                    selector = Selector.parse(pinned.version)
                except ValueError:
                    selector = Selector.parse(pinned.digest)
            else:
                selector = Selector.parse(pinned.digest)
    resolved = resolve_entry(config, kind, name, selector)
    path = pull_entry(config, resolved, store_for(config, cache_dir))
    return resolved, path


def record_lock(workspace: Path, config: LibraryConfig, resolved: Resolved, selector_text: str) -> None:
    path = lock_path(workspace)
    lock = read_lock(path)
    lock.upsert(
        LockEntry(
            source=config.id,
            kind=resolved.kind,
            name=resolved.name,
            selector=selector_text or "latest",
            version=resolved.version,
            digest=resolved.digest,
            fetched_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    )
    write_lock(path, lock)


def parse_kind_and_ref(text: str, default_kind: str = "skill") -> tuple[str, str, str, str]:
    raw = str(text or "").strip()
    kind = default_kind
    if raw.startswith("prompt:"):
        kind, raw = "prompt", raw[7:]
    if raw.startswith("skill:"):
        kind, raw = "skill", raw[6:]
    ref = parse_ref(raw)
    return kind, ref.source, ref.name, str(ref.selector)
