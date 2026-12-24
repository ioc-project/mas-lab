#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tree layouts, error statuses and retries of the GitHub client, on a scripted HTTP stub."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest
from library_ioa.plugins.github.client import GitHubClient, parse_repo
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.contracts.agent_comm import AgentCommError

API = "https://8.8.8.8"


class _Http:
    """Answers each request from a list (a callable or a (status, body, headers) tuple) or by URL fragment."""

    def __init__(self, *answers: Any, routes: dict[str, tuple[int, Any, dict[str, str]]] | None = None) -> None:
        self.answers = list(answers)
        self.routes = routes or {}
        self.urls: list[str] = []

    def request(self, method: str, url: str, headers: dict | None = None, params: dict | None = None) -> Any:
        self.urls.append(url)
        if self.answers:
            answer = self.answers.pop(0)
        else:
            answer = next(value for key, value in self.routes.items() if key in url)
        if isinstance(answer, Exception):
            raise answer
        status, body, hdrs = answer
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return SimpleNamespace(status_code=status, content=content, headers=hdrs)


def _client(http: _Http, **kw: Any) -> GitHubClient:
    return GitHubClient(url="https://github.com/acme/skills", api_url=API, http=http, **kw)  # type: ignore[arg-type]


def _tree(*paths: str) -> tuple[int, Any, dict[str, str]]:
    return 200, {"tree": [{"path": p, "type": "blob", "sha": "s", "size": 3} for p in paths] + [{"type": "tree"}]}, {}


def test_parse_repo() -> None:
    assert parse_repo("https://github.com/acme/skills.git") == ("acme", "skills")
    with pytest.raises(Unavailable, match="owner/repo"):
        parse_repo("https://github.com/acme")


def test_list_skill_dirs_across_layouts() -> None:
    tree = _tree(
        "SKILL.md",
        "skills/a/SKILL.md",
        ".agents/skills/b/SKILL.md",
        "c/SKILL.md",
        "deep/er/SKILL.md",
        "skills/a/extra.md",
        "skills/a/SKILL.md",
        "README.md",
    )
    names = _client(_Http(routes={"git/trees": tree}), path="skills").list_skill_dirs()
    assert names == ["skills", "a", "b", "c"]
    other = _tree("skillsx/q/SKILL.md", "skillsx/SKILL.md")
    assert _client(_Http(routes={"git/trees": other}), path="skillsx").list_skill_dirs() == ["q", "skillsx"]


def test_skill_files_and_folder_for() -> None:
    http = _Http(routes={"git/trees": _tree("skills/a/SKILL.md", "skills/a/x.py", "other/y", "SKILL.md")})
    client = _client(http, path="skills")
    assert [f["path"] for f in client.skill_files("a")] == ["SKILL.md", "x.py"]
    root = _client(_Http(routes={"git/trees": _tree("SKILL.md", "README.md")}))
    assert root.skill_files("skills") == [{"path": "SKILL.md", "sha": "s", "size": 3}]
    nested = _client(_Http(routes={"git/trees": _tree("q/SKILL.md", "q/a/b.md")}))
    assert [f["path"] for f in nested.skill_files("q")] == ["SKILL.md", "a/b.md"]
    with pytest.raises(NotFound, match="no SKILL.md"):
        _client(_Http(routes={"git/trees": _tree("README.md")})).skill_files("zzz")


def test_non_dict_and_non_list_payloads_are_empty() -> None:
    assert _client(_Http((200, [1], {}))).git_tree("main") == []
    assert _client(_Http((200, {"a": 1}, {}))).tags() == []
    assert _client(_Http((200, [{"name": "v1"}, 3, {"x": 1}], {}))).tags() == ["v1"]
    assert _client(_Http((200, b"", {}))).tags() == []


def test_file_bytes_variants() -> None:
    encoded = base64.b64encode(b"hi").decode()
    assert _client(_Http((200, {"encoding": "base64", "content": encoded}, {}))).file_bytes("/a") == b"hi"
    via_url = _Http((200, {"download_url": "https://raw.example.test/a"}, {}), (200, b"raw", {}))
    assert _client(via_url).file_bytes("a") == b"raw"
    with pytest.raises(NotFound, match="no content"):
        _client(_Http((200, {"encoding": "none"}, {}))).file_bytes("a")
    with pytest.raises(NotFound, match="missing"):
        _client(_Http((200, [1], {}))).file_bytes("a")


def test_status_errors() -> None:
    with pytest.raises(NotFound):
        _client(_Http((404, {}, {}))).tags()
    with pytest.raises(Unavailable, match="HTTP 403"):
        _client(_Http((403, {}, {}))).tags()
    with pytest.raises(NotFound, match="missing"):
        _client(_Http((404, b"", {}))).tarball()
    with pytest.raises(Unavailable, match="HTTP 500|HTTP 403"):
        _client(_Http((403, b"", {}))).tarball()
    assert _client(_Http((200, b"tar", {}))).tarball() == b"tar"


def test_changed_and_etag() -> None:
    assert _client(_Http((304, b"", {}))).changed('"e"') is False
    assert _client(_Http((200, b"{}", {}))).changed('"e"') is True
    assert _client(_Http((200, b"{}", {"ETag": '"e"'}))).tree_etag() == '"e"'
    assert _client(_Http((500, b"", {}), (500, b"", {}), (404, b"", {}))).tree_etag() is None


def test_request_retries_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("library_ioa.plugins.github.client.time.sleep", lambda _s: None)
    flaky = _Http(OSError("boom"), (429, b"", {"Retry-After": "0.5"}), (200, [], {}))
    assert _client(flaky).tags() == []
    with pytest.raises(Unavailable, match="request failed"):
        _client(_Http(OSError("a"), OSError("b"), OSError("c"))).tags()
    with pytest.raises(Unavailable, match="HTTP 502"):
        _client(_Http((502, b"", {}), (502, b"", {}), (502, b"", {}))).tags()
    moved = _Http((302, b"", {"location": API + "/other"}), (200, [], {}))
    assert _client(moved).tags() == []
    assert moved.urls[-1] == API + "/other"
    with pytest.raises(Unavailable, match="refus|private|host|redirect"):
        _client(_Http((302, b"", {"location": "http://127.0.0.1/x"}))).tags()
    with pytest.raises(Unavailable, match="blocked"):
        _client(_Http(AgentCommError("blocked"))).tags()
    with pytest.raises(Unavailable, match="gone"):
        _client(_Http(Unavailable("gone"))).tags()
