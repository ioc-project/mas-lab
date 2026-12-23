#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Recorded skills-library.com JSON shape, served locally. No live network."""

from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from mas.library.skill_catalog.plugins.skills_library import SkillsLibrarySource
from mas.runtime.catalog.errors import Unavailable
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, TrustPolicy

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _serve(root: Path) -> tuple[str, ThreadingHTTPServer]:
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(root), **kwargs)  # type: ignore[misc]

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    return f"http://{host}:{port}/", server


def test_recorded_index_lists_and_fetches(tmp_path: Path) -> None:
    root = tmp_path / "site"
    (root / "api").mkdir(parents=True)
    (root / "trees" / "pdf-tools").mkdir(parents=True)
    (root / "api" / "skills.json").write_text(
        (FIXTURES / "skills-library.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / "trees" / "pdf-tools" / "SKILL.md").write_text(
        (FIXTURES / "trees" / "pdf-tools" / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8"
    )
    url, server = _serve(root)
    try:
        source = SkillsLibrarySource(
            LibraryConfig(
                id="skills-library",
                protocol="skills-library",
                url=url,
                trust=TrustPolicy(local=True, require_digest=False),
            )
        )
        page = source.list("skill", query="pdf")
        assert page.entries[0].name == "pdf-tools"
        assert page.entries[0].description == "Work with PDF files"
        resolved = source.resolve("skill", "pdf-tools", Selector.parse("1.2.0"))
        body = source.fetch(resolved, "SKILL.md")
        assert b"name: pdf-tools" in body
        assert source.changed(resolved) is False
    finally:
        server.shutdown()


def test_file_url_on_another_host_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "site"
    (root / "api").mkdir(parents=True)
    (root / "api" / "skills.json").write_text(
        json.dumps(
            {
                "skills": [
                    {
                        "name": "pdf-tools",
                        "description": "Work with PDF files",
                        "version": "1.2.0",
                        "files": [
                            {
                                "path": "SKILL.md",
                                "url": "https://example.com/SKILL.md",
                                "digest": "sha256:" + "ab" * 32,
                                "size": 12,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    url, server = _serve(root)
    try:
        source = SkillsLibrarySource(
            LibraryConfig(
                id="skills-library",
                protocol="skills-library",
                url=url,
                trust=TrustPolicy(local=True, require_digest=False),
            )
        )
        resolved = source.resolve("skill", "pdf-tools", Selector.parse("1.2.0"))
        with pytest.raises(Unavailable, match="origin"):
            source.fetch(resolved, "SKILL.md")
    finally:
        server.shutdown()


def test_recorded_fixture_is_the_documented_json_shape() -> None:
    data = json.loads((FIXTURES / "skills-library.json").read_text(encoding="utf-8"))
    assert "skills" in data
    skill = data["skills"][0]
    assert {"name", "description", "version", "files"} <= set(skill)
    assert skill["files"][0]["path"] == "SKILL.md"
