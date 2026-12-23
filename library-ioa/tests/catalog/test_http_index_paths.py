#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Index building, selectors, redirects and errors of the http-index source, on a scripted HTTP stub."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from library_ioa.plugins.http_index.client import HttpIndexClient
from library_ioa.plugins.http_index.index import build_index, load_index, trust_of
from library_ioa.plugins.http_index.source import HttpIndexCatalogSource
from mas.runtime.catalog.contract import BUNDLE_PATH
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, Resolved, TrustPolicy
from mas.runtime.contracts.agent_comm import AgentCommError

BASE = "https://8.8.8.8/idx/"


class _Http:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def request(self, method: str, url: str, headers: dict | None = None) -> Any:
        self.calls.append(url)
        answer = self.routes.get(url, (404, b"", {}))
        if isinstance(answer, Exception):
            raise answer
        status, body, hdrs = answer
        return SimpleNamespace(status_code=status, content=body, headers=hdrs)


def _row(name: str, version: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "kind": "skill",
        "version": version,
        "digest": "sha256:" + version.replace(".", "0").ljust(64, "a"),
        "description": f"{name} tool",
        "url": f"{name}-{version}/",
        "files": [{"path": "SKILL.md", "size": 1, "digest": "sha256:" + "ab" * 32, "executable": False}, "junk"],
        **extra,
    }


def _source(rows: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> HttpIndexCatalogSource:
    routes: dict[str, Any] = {BASE + "index.json": (200, json.dumps({"entries": rows + ["x"]}).encode(), {})}
    routes.update(extra or {})
    config = LibraryConfig(id="idx", protocol="http-index", url=BASE, trust=TrustPolicy(local=False))
    return HttpIndexCatalogSource(config, inner=SimpleNamespace(client=_Http(routes)))


def test_build_index_with_prompts_and_odd_frontmatter(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "PROMPT.md").write_text("---\ndescription: say hi\n---\nHi\n", encoding="utf-8")
    (tmp_path / "both").mkdir()
    (tmp_path / "both" / "PROMPT.md").write_text("x", encoding="utf-8")
    (tmp_path / "both" / "SKILL.md").write_text("---\nversion: 3\n---\n", encoding="utf-8")
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "SKILL.md").write_text("---\n: : [\n---\n", encoding="utf-8")
    (tmp_path / "open").mkdir()
    (tmp_path / "open" / "SKILL.md").write_text("---\nname: open\n", encoding="utf-8")
    (tmp_path / "list").mkdir()
    (tmp_path / "list" / "SKILL.md").write_text("---\n- a\n---\n", encoding="utf-8")
    entries = {(e["name"], e["kind"]): e for e in build_index(tmp_path)["entries"]}
    assert entries[("p", "prompt")]["description"] == "say hi"
    assert ("both", "prompt") not in entries
    assert entries[("both", "skill")]["version"] == "3"
    assert entries[("bad", "skill")]["description"] == ""
    assert entries[("open", "skill")]["description"] == ""
    assert entries[("list", "skill")]["description"] == ""


def test_load_index_and_trust() -> None:
    assert load_index({"entries": [{"a": 1}, 2]}) == [{"a": 1}]
    assert load_index("[1]") == []
    assert trust_of({"trust": {"level": "bogus"}}).level.value == "none"
    assert trust_of({"trust": "x"}).evidence == "digest"


def test_list_groups_versions_and_pages() -> None:
    source = _source([_row("a", "1.0.0"), _row("a", "2.0.0"), _row("b", "1.0.0"), _row("c", "1.0.0", kind="prompt")])
    page = source.list("skill", limit=1)
    assert page.entries[0].name == "a"
    assert page.entries[0].latest == "2.0.0"
    assert page.next_cursor == "1"
    assert [e.name for e in source.list("skill", cursor="1").entries] == ["b"]
    assert [e.name for e in source.list("skill", query="B TOOL").entries] == ["b"]
    assert source.list("prompt").entries[0].name == "c"


def test_resolve_selectors_and_errors() -> None:
    source = _source([_row("a", "1.0.0"), _row("a", "2.0.0"), _row("solo", "")])
    with pytest.raises(NotFound, match="no skill named"):
        source.resolve("skill", "zzz", Selector.latest())
    assert source.resolve("skill", "a", Selector.parse("1.0.0")).version == "1.0.0"
    assert source.resolve("skill", "a", Selector.latest()).version == "2.0.0"
    digest = _row("a", "1.0.0")["digest"]
    assert source.resolve("skill", "a", Selector.parse(digest)).version == "1.0.0"
    assert source.resolve("skill", "solo", Selector.latest()).version == ""
    with pytest.raises(NotFound, match="no version matching"):
        source.resolve("skill", "a", Selector.parse("sha256:" + "00" * 32))
    with pytest.raises(NotFound, match="no version matching"):
        source.resolve("skill", "a", Selector.parse("9.9.9"))


def test_fetch_changed_and_origin() -> None:
    source = _source(
        [_row("a", "1.0.0")],
        {BASE + "a-1.0.0/SKILL.md": (200, b"body", {}), BASE + "a-1.0.0": (200, b"bundle", {})},
    )
    resolved = source.resolve("skill", "a", Selector.latest())
    assert source.fetch(resolved, "SKILL.md") == b"body"
    assert source.changed(resolved) is False
    bundle = Resolved(name="a", kind="skill", version="1", digest="d", uri="a-1.0.0")
    assert source.fetch(bundle, BUNDLE_PATH) == b"bundle"
    stray = Resolved(name="a", kind="skill", version="1", digest="d", uri="https://elsewhere.test/")
    with pytest.raises(Unavailable):
        source.fetch(stray, "SKILL.md")
    gone = Resolved(name="gone", kind="skill", version="1", digest="d", selector="latest")
    assert source.changed(gone) is True


def test_layers_carry_headers_and_local() -> None:
    layers = HttpIndexCatalogSource.protocol_layers({"url": BASE, "headers": {"X": "1"}, "local": True})
    assert layers[0]["params"]["headers"] == {"X": "1"}
    assert layers[0]["params"]["local"] is True


def test_client_redirects_and_errors() -> None:
    other = BASE + "moved.json"
    http = _Http(
        {
            BASE + "index.json": (302, b"", {"location": other}),
            other: (200, b'{"entries": []}', {}),
        }
    )
    assert HttpIndexClient(BASE, http=http).index() == []  # type: ignore[arg-type]
    loop = _Http({BASE + "index.json": (302, b"", {"location": BASE + "index.json"})})
    with pytest.raises(Unavailable, match="too many redirects"):
        HttpIndexClient(BASE, http=loop).index()  # type: ignore[arg-type]
    private = _Http({BASE + "index.json": (302, b"", {"location": "http://127.0.0.1/x"})})
    with pytest.raises(Unavailable):
        HttpIndexClient(BASE, http=private).index()  # type: ignore[arg-type]
    with pytest.raises(NotFound):
        HttpIndexClient(BASE, http=_Http({})).index()  # type: ignore[arg-type]
    with pytest.raises(Unavailable, match="HTTP 500"):
        HttpIndexClient(BASE, http=_Http({BASE + "index.json": (500, b"", {})})).index()  # type: ignore[arg-type]
    for exc, text in ((AgentCommError("blocked"), "blocked"), (OSError("down"), "request failed")):
        with pytest.raises(Unavailable, match=text):
            HttpIndexClient(BASE, http=_Http({BASE + "index.json": exc})).index()  # type: ignore[arg-type]
    with pytest.raises(Unavailable, match="gone"):
        HttpIndexClient(BASE, http=_Http({BASE + "index.json": Unavailable("gone")})).index()  # type: ignore[arg-type]
