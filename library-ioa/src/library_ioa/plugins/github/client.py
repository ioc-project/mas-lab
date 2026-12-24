#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""GitHub REST subset used to list and fetch a directory of skills. No env reads."""

from __future__ import annotations

import base64
import json
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.contracts.agent_comm import AgentCommError

from library_ioa.plugins.http_layer.pin import check_redirect

_SKILL_LAYOUTS = ("skills", ".agents/skills", ".claude/skills")
_TIMEOUT = 30.0
_RETRIES = 3


def parse_repo(url: str) -> tuple[str, str]:
    parts = urlparse(str(url or "").strip())
    segs = [s for s in (parts.path or "").split("/") if s]
    if len(segs) < 2:
        raise Unavailable(f"github URL {url!r} needs https://github.com/owner/repo")
    owner, repo = segs[0], segs[1].removesuffix(".git")
    return owner, repo


class GitHubClient:
    def __init__(
        self,
        *,
        url: str,
        api_url: str = "",
        headers: dict[str, str] | None = None,
        ref: str = "main",
        path: str = "",
        local: bool = False,
        http: httpx.Client | None = None,
    ) -> None:
        self.url = url
        self.owner, self.repo = parse_repo(url)
        self.api_url = (api_url or "https://api.github.com").rstrip("/")
        self.headers = dict(headers or {})
        self.ref = ref or "main"
        self.path = path.strip("/")
        self.local = local
        self._etag: dict[str, str] = {}
        if http is None:
            from library_ioa.plugins.http_layer.transport import HttpCallTransport

            self._transport = HttpCallTransport(
                url=self.api_url, headers=self.headers, pin=True, local=local, timeout=_TIMEOUT
            )
            http = self._transport.client
        self._http = http

    def list_skill_dirs(self, ref: str | None = None) -> list[str]:
        tree = self.git_tree(ref or self.ref)
        names: list[str] = []
        prefixes = [f"{self.path}/" if self.path else ""] + [f"{layout}/" for layout in _SKILL_LAYOUTS]
        seen: set[str] = set()
        for item in tree:
            if item.get("type") != "blob":
                continue
            p = str(item.get("path") or "")
            if not p.endswith("/SKILL.md") and p != "SKILL.md":
                continue
            folder = p[: -len("/SKILL.md")] if p.endswith("/SKILL.md") else ""
            if p == "SKILL.md":
                name = self.repo
                if name not in seen:
                    names.append(name)
                    seen.add(name)
                continue
            for prefix in prefixes:
                if prefix and folder.startswith(prefix.rstrip("/") + "/"):
                    name = folder[len(prefix) :].split("/", 1)[0]
                    break
            else:
                if self.path and folder.startswith(self.path):
                    rest = folder[len(self.path) :].lstrip("/")
                    name = rest.split("/", 1)[0] if rest else folder.rsplit("/", 1)[-1]
                elif "/" not in folder:
                    name = folder
                else:
                    continue
            if name and name not in seen:
                names.append(name)
                seen.add(name)
        return names

    def skill_files(self, name: str, ref: str | None = None) -> list[dict[str, Any]]:
        tree = self.git_tree(ref or self.ref)
        folder = self.folder_for(name, tree)
        prefix = f"{folder}/" if folder else ""
        files: list[dict[str, Any]] = []
        for item in tree:
            p = str(item.get("path") or "")
            if item.get("type") != "blob":
                continue
            if folder and not p.startswith(prefix):
                continue
            if not folder and p != "SKILL.md" and not p.startswith(name + "/"):
                continue
            rel = p[len(prefix) :] if prefix else (p if p != "SKILL.md" else "SKILL.md")
            if not folder and p.startswith(name + "/"):
                rel = p[len(name) + 1 :]
            files.append({"path": rel, "sha": item.get("sha"), "size": int(item.get("size") or 0)})
        return files

    def tags(self) -> list[str]:
        payload = self._get(f"/repos/{self.owner}/{self.repo}/tags")
        if not isinstance(payload, list):
            return []
        return [str(item.get("name")) for item in payload if isinstance(item, dict) and item.get("name")]

    def git_tree(self, ref: str) -> list[dict[str, Any]]:
        payload = self._get(f"/repos/{self.owner}/{self.repo}/git/trees/{ref}", params={"recursive": "1"})
        if not isinstance(payload, dict):
            return []
        tree = payload.get("tree") or []
        return [item for item in tree if isinstance(item, dict)]

    def file_bytes(self, path: str, ref: str | None = None) -> bytes:
        payload = self._get(
            f"/repos/{self.owner}/{self.repo}/contents/{path.lstrip('/')}",
            params={"ref": ref or self.ref},
        )
        if not isinstance(payload, dict):
            raise NotFound(f"github file {path!r} is missing")
        encoding = str(payload.get("encoding") or "")
        content = str(payload.get("content") or "")
        if encoding == "base64":
            return base64.b64decode(content)
        if "download_url" in payload and payload["download_url"]:
            return self._get_bytes(str(payload["download_url"]))
        raise NotFound(f"github file {path!r} has no content")

    def tarball(self, ref: str | None = None) -> bytes:
        return self._get_bytes(f"{self.api_url}/repos/{self.owner}/{self.repo}/tarball/{ref or self.ref}")

    def changed(self, etag: str, ref: str | None = None) -> bool:
        url = f"{self.api_url}/repos/{self.owner}/{self.repo}/git/trees/{ref or self.ref}"
        headers = dict(self.headers)
        headers["If-None-Match"] = etag
        status, _body, _hdrs = self._request("GET", url, headers=headers, params={"recursive": "1"})
        return status != 304

    def tree_etag(self, ref: str | None = None) -> str | None:
        url = f"{self.api_url}/repos/{self.owner}/{self.repo}/git/trees/{ref or self.ref}"
        status, _body, hdrs = self._request("GET", url, params={"recursive": "1"})
        if status == 200:
            return hdrs.get("etag") or hdrs.get("ETag")
        return None

    def folder_for(self, name: str, tree: list[dict[str, Any]]) -> str:
        candidates = []
        if self.path:
            candidates.append(f"{self.path}/{name}")
        candidates.extend(f"{layout}/{name}" for layout in _SKILL_LAYOUTS)
        candidates.append(name)
        paths = {str(item.get("path") or "") for item in tree}
        for folder in candidates:
            if f"{folder}/SKILL.md" in paths:
                return folder
        if "SKILL.md" in paths:
            return ""
        raise NotFound(f"github skill {name!r} has no SKILL.md")

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        status, body, _hdrs = self._request("GET", f"{self.api_url}{path}", params=params)
        if status == 404:
            raise NotFound(f"github {path} is missing")
        if status >= 400:
            raise Unavailable(f"github {path} returned HTTP {status}")
        if not body:
            return None
        return json.loads(body)

    def _get_bytes(self, url: str) -> bytes:
        status, body, _hdrs = self._request("GET", url)
        if status == 404:
            raise NotFound(f"github URL {url} is missing")
        if status >= 400:
            raise Unavailable(f"github URL returned HTTP {status}")
        return body

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        hdrs = {"Accept": "application/vnd.github+json", **self.headers, **(headers or {})}
        last: Unavailable | None = None
        current = url
        for attempt in range(_RETRIES):
            try:
                response = self._http.request(method, current, headers=hdrs, params=params)
            except AgentCommError as exc:
                raise Unavailable(str(exc)) from exc
            except Unavailable:
                raise
            except Exception as exc:
                last = Unavailable(f"github request failed: {exc}")
                time.sleep(0.05 * (attempt + 1))
                continue
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location") or ""
                try:
                    current = check_redirect(current, location, local=self.local, had_credentials=bool(self.headers))
                except AgentCommError as exc:
                    raise Unavailable(str(exc)) from exc
                continue
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else 0.2
                time.sleep(min(delay, 2.0))
                last = Unavailable(f"github HTTP {response.status_code}")
                continue
            return response.status_code, response.content, dict(response.headers)
        raise last or Unavailable("github request failed")
