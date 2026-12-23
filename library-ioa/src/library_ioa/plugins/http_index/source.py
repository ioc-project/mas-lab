#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""catalog_source plugin named http-index."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

from mas.runtime.catalog.contract import BUNDLE_PATH
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.catalog.listing import page_start
from mas.runtime.catalog.selector import Selector, pick_version
from mas.runtime.catalog.text import cap_description
from mas.runtime.catalog.types import EntryInfo, FileEntry, LibraryConfig, ListPage, Resolved
from mas.runtime.contracts.agent_comm import AgentCommError

from library_ioa.plugins.http_index.client import HttpIndexClient
from library_ioa.plugins.http_index.index import trust_of
from library_ioa.plugins.http_layer.pin import require_same_origin


class HttpIndexCatalogSource:
    @classmethod
    def protocol_layers(cls, spec: dict[str, Any] | None) -> list[dict[str, Any]]:
        """``protocol: http-index`` plus a url is sugar for pinned ``[http]`` under the source."""
        raw = dict(spec or {})
        url = str(raw.get("url") or "").strip()
        params: dict[str, Any] = {"pin": True, "follow_redirects": False, "timeout": 30.0}
        if url:
            params["url"] = url
        if raw.get("headers"):
            params["headers"] = dict(raw["headers"])
        if raw.get("local"):
            params["local"] = True
        return [{"layer": "http", "for": ["catalog"], "params": params}]

    def __init__(self, config: LibraryConfig, *, inner: Any = None, **_kwargs: object) -> None:
        self.config = config
        if inner is None:
            from mas.runtime.catalog.compose import compose_catalog_http

            inner = compose_catalog_http(config, config.url)
        self.inner = inner
        self.client = HttpIndexClient(
            config.url, headers=dict(config.headers), local=config.trust.local, http=inner.client
        )

    def list(
        self,
        kind: str,
        *,
        query: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> ListPage:
        rows = [row for row in self.client.index() if str(row.get("kind") or "skill") == kind]
        if query:
            q = query.lower()
            rows = [
                row
                for row in rows
                if q in str(row.get("name") or "").lower() or q in str(row.get("description") or "").lower()
            ]
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(str(row.get("name") or ""), []).append(row)
        names = sorted(grouped)
        start = page_start(cursor)
        cap = limit if limit is not None else len(names)
        slice_names = names[start : start + cap]
        entries = []
        for name in slice_names:
            versions = tuple(str(r.get("version") or "") for r in grouped[name] if r.get("version"))
            latest = pick_version(versions, Selector.latest()) or (versions[-1] if versions else "")
            head = grouped[name][-1]
            entries.append(
                EntryInfo(
                    name=name,
                    kind=kind,
                    versions=versions,
                    latest=latest,
                    description=cap_description(str(head.get("description") or "")),
                    digest=str(head.get("digest") or "") or None,
                    trust=trust_of(head),
                )
            )
        next_cursor = str(start + cap) if start + cap < len(names) else None
        return ListPage(entries=tuple(entries), next_cursor=next_cursor)

    def resolve(self, kind: str, name: str, selector: Selector) -> Resolved:
        rows = [
            row
            for row in self.client.index()
            if str(row.get("name") or "") == name and str(row.get("kind") or "skill") == kind
        ]
        if not rows:
            raise NotFound(f"http-index library {self.config.id!r} has no {kind} named {name!r}")
        if selector.kind == "digest":
            match = next((row for row in rows if str(row.get("digest") or "") == selector.value), None)
        else:
            versions = tuple(str(row.get("version") or "") for row in rows)
            chosen = pick_version(versions, selector) if selector.kind != "tag" else selector.value
            if selector.kind == "tag":
                match = next((row for row in rows if str(row.get("version") or "") == chosen), None)
            else:
                match = next((row for row in rows if str(row.get("version") or "") == chosen), None)
            if match is None and selector.kind == "latest" and len(rows) == 1:
                match = rows[0]
        if match is None:
            raise NotFound(f"http-index library {self.config.id!r} {kind} {name!r} has no version matching {selector}")
        files = tuple(
            FileEntry(
                path=str(item.get("path") or ""),
                size=int(item.get("size") or 0),
                digest=str(item.get("digest") or ""),
                executable=bool(item.get("executable")),
            )
            for item in (match.get("files") or [])
            if isinstance(item, dict)
        )
        return Resolved(
            name=name,
            kind=kind,
            version=str(match.get("version") or ""),
            digest=str(match.get("digest") or ""),
            files=files,
            source_id=self.config.id,
            selector=str(selector),
            uri=str(match.get("url") or ""),
            publisher=str(match.get("publisher") or ""),
            trust=trust_of(match),
        )

    def fetch(self, resolved: Resolved, path: str) -> bytes:
        base = resolved.uri or ""
        if path == BUNDLE_PATH:
            url = urljoin(self.client.url, base)
        else:
            url = urljoin(self.client.url, urljoin(base if base.endswith("/") else base + "/", path))
        try:
            return self.client.get_bytes(require_same_origin(self.client.url, url))
        except AgentCommError as exc:
            raise Unavailable(str(exc)) from exc

    def changed(self, resolved: Resolved) -> bool:
        try:
            current = self.resolve(resolved.kind, resolved.name, Selector.parse(resolved.selector or "latest"))
        except NotFound:
            return True
        return current.digest != resolved.digest
