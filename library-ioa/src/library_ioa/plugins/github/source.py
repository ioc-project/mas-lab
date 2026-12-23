#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""catalog_source plugin named github."""

from __future__ import annotations

from typing import Any

from mas.runtime.catalog.contract import BUNDLE_PATH
from mas.runtime.catalog.digest import sha256_bytes
from mas.runtime.catalog.errors import NotFound, PathUnsafe
from mas.runtime.catalog.listing import page_start
from mas.runtime.catalog.selector import Selector, pick_version
from mas.runtime.catalog.types import EntryInfo, FileEntry, LibraryConfig, ListPage, Resolved, Trust, TrustLevel

from library_ioa.plugins.github.client import GitHubClient


class GitHubCatalogSource:
    @classmethod
    def protocol_layers(cls, spec: dict[str, Any] | None) -> list[dict[str, Any]]:
        """``protocol: github`` plus an api url is sugar for pinned ``[http]`` under the source."""
        raw = dict(spec or {})
        url = str(raw.get("api_url") or "https://api.github.com").strip() or "https://api.github.com"
        params: dict[str, Any] = {"url": url, "pin": True, "follow_redirects": False, "timeout": 30.0}
        if raw.get("headers"):
            params["headers"] = dict(raw["headers"])
        if raw.get("local"):
            params["local"] = True
        return [{"layer": "http", "for": ["catalog"], "params": params}]

    def __init__(self, config: LibraryConfig, *, inner: Any = None, **_kwargs: object) -> None:
        self.config = config
        if inner is None:
            from mas.runtime.catalog.compose import compose_catalog_http

            inner = compose_catalog_http(config, config.api_url or "https://api.github.com")
        self.inner = inner
        self.client = GitHubClient(
            url=config.url,
            api_url=config.api_url,
            headers=dict(config.headers),
            ref=config.ref,
            path=config.path,
            local=config.trust.local,
            http=inner.client,
        )

    def list(
        self,
        kind: str,
        *,
        query: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> ListPage:
        if kind != "skill":
            return ListPage()
        names = self.client.list_skill_dirs()
        if query:
            q = query.lower()
            names = [name for name in names if q in name.lower()]
        start = page_start(cursor)
        cap = limit if limit is not None else len(names)
        page = names[start : start + cap]
        tags = tuple(self.client.tags())
        latest = pick_version(tags, Selector.latest()) or self.client.ref
        entries = tuple(
            EntryInfo(
                name=name,
                kind="skill",
                versions=tags,
                latest=latest or "",
                description="",
                trust=Trust(TrustLevel.NONE, "digest"),
                publisher=self.client.owner,
            )
            for name in page
        )
        next_cursor = str(start + cap) if start + cap < len(names) else None
        return ListPage(entries=entries, next_cursor=next_cursor)

    def resolve(self, kind: str, name: str, selector: Selector) -> Resolved:
        if kind != "skill":
            raise NotFound(f"github library {self.config.id!r} has no {kind} named {name!r}")
        tags = tuple(self.client.tags())
        if selector.kind == "digest":
            ref = self.client.ref
        elif selector.kind == "tag":
            ref = selector.value
        elif selector.kind == "latest":
            ref = pick_version(tags, selector) or self.client.ref
        else:
            chosen = pick_version(tags, selector)
            if chosen is None:
                raise NotFound(f"github library {self.config.id!r} skill {name!r} has no version matching {selector}")
            ref = chosen
        files_meta = self.client.skill_files(name, ref=ref)
        if len(files_meta) > self.config.trust.max_files:
            raise PathUnsafe(
                f"github library {self.config.id!r} skill {name!r} has {len(files_meta)} files; "
                f"cap is {self.config.trust.max_files}"
            )
        files: list[FileEntry] = []
        for item in files_meta:
            rel = item["path"]
            size = int(item.get("size") or 0)
            if size > self.config.trust.max_file_bytes:
                raise PathUnsafe(f"file {rel!r} is {size} bytes; cap is {self.config.trust.max_file_bytes}")
            data = self.client.file_bytes(self._repo_path(name, rel, ref), ref=ref)
            if len(data) > self.config.trust.max_file_bytes:
                raise PathUnsafe(f"file {rel!r} is {len(data)} bytes; cap is {self.config.trust.max_file_bytes}")
            files.append(
                FileEntry(path=rel, size=len(data), digest=sha256_bytes(data), executable=rel.startswith("scripts/"))
            )
        files_t = tuple(sorted(files, key=lambda item: item.path))
        from mas.runtime.catalog.digest import bundle_digest
        from mas.runtime.catalog.errors import DigestMismatch

        digest = bundle_digest(files_t)
        if selector.kind == "digest" and digest != selector.value:
            raise DigestMismatch(
                f"github library {self.config.id!r} skill {name!r}: "
                f"computed {digest}, selector asked for {selector.value}"
            )
        etag = self.client.tree_etag(ref)
        return Resolved(
            name=name,
            kind="skill",
            version=ref,
            digest=digest,
            files=files_t,
            etag=etag,
            source_id=self.config.id,
            selector=str(selector),
            publisher=self.client.owner,
            trust=Trust(TrustLevel.NONE, "digest"),
        )

    def fetch(self, resolved: Resolved, path: str) -> bytes:
        git_ref = resolved.version or self.client.ref
        if path == BUNDLE_PATH:
            return self.client.tarball(git_ref)
        return self.client.file_bytes(self._repo_path(resolved.name, path, git_ref), ref=git_ref)

    def changed(self, resolved: Resolved) -> bool:
        git_ref = resolved.version or self.client.ref
        if not resolved.etag:
            return True
        return self.client.changed(resolved.etag, git_ref)

    def _repo_path(self, name: str, rel: str, ref: str) -> str:
        tree = self.client.git_tree(ref)
        folder = self.client.folder_for(name, tree)
        if folder:
            return f"{folder}/{rel}"
        return rel
