#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Error, paging and selector paths of the skills-library adapter, on an in-memory index."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.skill_catalog.plugins.skills_library import SkillsLibrarySource
from mas.runtime.catalog.digest import sha256_bytes
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, TrustPolicy

BASE = "http://lib.test/"


class _Client:
    def __init__(self, pages: dict[str, tuple[int, bytes]]) -> None:
        self.pages = pages

    def request(self, method: str, url: str, headers: dict[str, str] | None = None) -> Any:
        status, body = self.pages.get(url, (404, b""))
        return SimpleNamespace(status_code=status, content=body)


def _source(skills: Any, extra: dict[str, tuple[int, bytes]] | None = None) -> SkillsLibrarySource:
    pages = {BASE + "api/skills.json": (200, json.dumps(skills).encode())}
    pages.update(extra or {})
    config = LibraryConfig(
        id="lib", protocol="skills-library", url=BASE, trust=TrustPolicy(local=True, require_digest=False)
    )
    return SkillsLibrarySource(config, inner=SimpleNamespace(client=_Client(pages)))


ROWS = [
    {"name": "alpha", "description": "first", "version": "1.0.0", "url": "alpha.md"},
    {"name": "beta", "description": "second tool", "version": "2.0.0"},
    {
        "name": "gamma",
        "description": "third",
        "digest": "sha256:" + "cd" * 32,
        "files": [{"path": "SKILL.md", "url": "g.md", "digest": "sha256:" + "ab" * 32, "size": 3}],
    },
    "not-a-row",
]


def test_protocol_layers_carry_url_and_local() -> None:
    layers = SkillsLibrarySource.protocol_layers({"url": " http://x/ ", "local": True})
    assert layers[0]["params"]["url"] == "http://x/"
    assert layers[0]["params"]["local"] is True
    assert "url" not in SkillsLibrarySource.protocol_layers(None)[0]["params"]


def test_list_pages_filters_and_ignores_other_kinds() -> None:
    source = _source(ROWS)
    assert source.list("prompt").entries == ()
    page = source.list("skill", limit=2)
    assert [e.name for e in page.entries] == ["alpha", "beta"]
    assert page.next_cursor == "2"
    last = source.list("skill", cursor=page.next_cursor, limit=2)
    assert [e.name for e in last.entries] == ["gamma"]
    assert last.next_cursor is None
    assert [e.name for e in source.list("skill", query="SECOND").entries] == ["beta"]


def test_index_as_bare_list_and_bad_index() -> None:
    assert len(_source(ROWS[:2]).list("skill").entries) == 2
    with pytest.raises(Unavailable, match="not a list"):
        _source({"skills": "x"}).list("skill")


def test_resolve_errors_and_digest_selector() -> None:
    body = b"hello"
    source = _source(ROWS, {BASE + "alpha.md": (200, body), BASE + "beta/SKILL.md": (200, b"b")})
    with pytest.raises(NotFound):
        source.resolve("prompt", "alpha", Selector.parse("latest"))
    with pytest.raises(NotFound, match="no skill named"):
        source.resolve("skill", "missing", Selector.parse("latest"))
    resolved = source.resolve("skill", "alpha", Selector.parse("latest"))
    assert resolved.files[0].digest == sha256_bytes(body)
    with pytest.raises(NotFound, match="does not match"):
        source.resolve("skill", "alpha", Selector.parse("sha256:" + "00" * 32))
    with pytest.raises(NotFound, match="no version matching"):
        source.resolve("skill", "alpha", Selector.parse("9.9.9"))
    gamma = source.resolve("skill", "gamma", Selector.parse("latest"))
    assert gamma.digest == "sha256:" + "cd" * 32
    assert source.resolve("skill", "beta", Selector.parse("2.0.0")).files[0].path == "SKILL.md"


def test_fetch_errors() -> None:
    rows = [
        {"name": "alpha", "version": "1", "files": [{"path": "SKILL.md", "url": "a.md", "digest": "d", "size": 1}]},
        {"name": "nourl", "version": "1", "files": [{"path": "SKILL.md", "digest": "d", "size": 1}]},
    ]
    source = _source(rows, {BASE + "a.md": (500, b"")})
    alpha = source.resolve("skill", "alpha", Selector.parse("latest"))
    with pytest.raises(Unavailable, match="HTTP 500"):
        source.fetch(alpha, "SKILL.md")
    with pytest.raises(NotFound, match="no file"):
        source.fetch(alpha, "other.md")
    nourl = source.resolve("skill", "nourl", Selector.parse("latest"))
    with pytest.raises(NotFound, match="no url"):
        source.fetch(nourl, "SKILL.md")
    gone = SimpleNamespace(name="gone", kind="skill")
    with pytest.raises(NotFound, match="no skill named"):
        source.fetch(gone, "SKILL.md")  # type: ignore[arg-type]


def test_changed_when_digest_moves_or_skill_disappears() -> None:
    rows = [{"name": "alpha", "version": "1", "digest": "sha256:" + "11" * 32, "url": "a.md"}]
    source = _source(rows, {BASE + "a.md": (200, b"x")})
    resolved = source.resolve("skill", "alpha", Selector.parse("latest"))
    assert source.changed(resolved) is False
    moved = _source([{**rows[0], "digest": "sha256:" + "22" * 32}], {BASE + "a.md": (200, b"x")})
    assert moved.changed(resolved) is True
    assert _source([]).changed(resolved) is True


def test_headers_and_default_compose() -> None:
    config = LibraryConfig(
        id="lib",
        protocol="skills-library",
        url="http://127.0.0.1:1/",
        trust=TrustPolicy(local=True, require_digest=False),
    )
    assert SkillsLibrarySource(config).inner is not None
