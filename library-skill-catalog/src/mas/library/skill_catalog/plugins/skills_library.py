#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""catalog_source adapter for the skills-library.com JSON index. Not a generic protocol."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

from mas.runtime.catalog.digest import bundle_digest, sha256_bytes
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.catalog.listing import page_start
from mas.runtime.catalog.selector import Selector, pick_version
from mas.runtime.catalog.text import cap_description
from mas.runtime.catalog.types import EntryInfo, FileEntry, LibraryConfig, ListPage, Resolved, Trust, TrustLevel
from mas.runtime.contracts.agent_comm import AgentCommError

INDEX_PATH = "api/skills.json"


class SkillsLibrarySource:
    @classmethod
    def protocol_layers(cls, spec: dict[str, Any] | None) -> list[dict[str, Any]]:
        raw = dict(spec or {})
        url = str(raw.get("url") or "").strip()
        params: dict[str, Any] = {"pin": True, "follow_redirects": False, "timeout": 30.0}
        if url:
            params["url"] = url
        if raw.get("local"):
            params["local"] = True
        return [{"layer": "http", "for": ["catalog"], "params": params}]

    def __init__(self, config: LibraryConfig, *, inner: Any = None, **_kwargs: object) -> None:
        self.config = config
        self._base = str(config.url or "").rstrip("/") + "/"
        if inner is None:
            from mas.runtime.catalog.compose import compose_catalog_http

            inner = compose_catalog_http(config, self._base)
        self.inner = inner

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
        rows = self._index()
        if query:
            q = query.lower()
            rows = [
                row
                for row in rows
                if q in str(row.get("name") or "").lower() or q in str(row.get("description") or "").lower()
            ]
        start = page_start(cursor)
        cap = limit if limit is not None else len(rows)
        page = rows[start : start + cap]
        entries = tuple(_entry(row) for row in page)
        next_cursor = str(start + cap) if start + cap < len(rows) else None
        return ListPage(entries=entries, next_cursor=next_cursor)

    def resolve(self, kind: str, name: str, selector: Selector) -> Resolved:
        if kind != "skill":
            raise NotFound(f"skills-library {self.config.id!r} has no {kind} named {name!r}")
        match = next((row for row in self._index() if str(row.get("name") or "") == name), None)
        if match is None:
            raise NotFound(f"skills-library {self.config.id!r} has no skill named {name!r}")
        files = self._files(match)
        digest = str(match.get("digest") or "") or bundle_digest(files)
        version = str(match.get("version") or digest)
        if selector.kind == "digest" and digest != selector.value:
            raise NotFound(
                f"skills-library {self.config.id!r} skill {name!r} digest {digest} does not match {selector.value}"
            )
        versions = (version,) if version else ()
        if selector.kind in {"exact", "range", "latest"} and versions:
            chosen = pick_version(versions, selector)
            if chosen is None:
                raise NotFound(f"skills-library {self.config.id!r} skill {name!r} has no version matching {selector}")
        return Resolved(
            name=name,
            kind="skill",
            version=version,
            digest=digest,
            files=files,
            source_id=self.config.id,
            selector=str(selector),
            publisher=str(match.get("publisher") or ""),
            trust=Trust(TrustLevel.NONE, "digest"),
        )

    def fetch(self, resolved: Resolved, path: str) -> bytes:
        match = next((row for row in self._index() if str(row.get("name") or "") == resolved.name), None)
        if match is None:
            raise NotFound(f"skills-library {self.config.id!r} has no skill named {resolved.name!r}")
        target = next((item for item in self._file_rows(match) if str(item.get("path") or "") == path), None)
        if target is None:
            raise NotFound(f"skills-library {self.config.id!r} skill {resolved.name!r} has no file {path!r}")
        href = str(target.get("url") or "")
        if not href:
            raise NotFound(f"skills-library {self.config.id!r} file {path!r} has no url")
        return self._get(urljoin(self._base, href))

    def changed(self, resolved: Resolved) -> bool:
        try:
            current = self.resolve(resolved.kind, resolved.name, Selector.parse(resolved.selector or "latest"))
        except NotFound:
            return True
        return current.digest != resolved.digest

    def _index(self) -> list[dict[str, Any]]:
        raw = json.loads(self._get(urljoin(self._base, INDEX_PATH)))
        rows = raw.get("skills") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            raise Unavailable(f"skills-library {self.config.id!r} index is not a list of skills")
        return [row for row in rows if isinstance(row, dict)]

    def _get(self, url: str) -> bytes:
        try:
            if urlsplit(url).netloc.lower() != urlsplit(self._base).netloc.lower():
                raise AgentCommError("skills-library fetch must stay on the same origin")
            response = self.inner.client.request("GET", url, headers=dict(self.config.headers))
        except AgentCommError as exc:
            raise Unavailable(str(exc)) from exc
        if response.status_code == 404:
            raise NotFound(f"skills-library missing {url}")
        if response.status_code >= 400:
            raise Unavailable(f"skills-library HTTP {response.status_code}")
        return response.content

    def _file_rows(self, row: Mapping[str, Any]) -> list[dict[str, Any]]:
        files = row.get("files")
        if isinstance(files, list) and files:
            return [item for item in files if isinstance(item, dict) and item.get("path")]
        href = str(row.get("url") or "")
        if href:
            return [{"path": "SKILL.md", "url": href}]
        return [{"path": "SKILL.md", "url": urljoin(self._base, f"{row.get('name')}/SKILL.md")}]

    def _files(self, row: Mapping[str, Any]) -> tuple[FileEntry, ...]:
        entries: list[FileEntry] = []
        for item in self._file_rows(row):
            path = str(item.get("path") or "")
            digest = str(item.get("digest") or "")
            size = int(item.get("size") or 0)
            if not digest:
                data = self._get(urljoin(self._base, str(item.get("url") or "")))
                digest = sha256_bytes(data)
                size = len(data)
            entries.append(FileEntry(path=path, size=size, digest=digest))
        return tuple(entries)


def _entry(row: Mapping[str, Any]) -> EntryInfo:
    version = str(row.get("version") or "")
    return EntryInfo(
        name=str(row.get("name") or ""),
        kind="skill",
        versions=(version,) if version else (),
        latest=version,
        description=cap_description(str(row.get("description") or "")),
        digest=str(row.get("digest") or "") or None,
        publisher=str(row.get("publisher") or ""),
        trust=Trust(TrustLevel.NONE, "digest"),
    )
