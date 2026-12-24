#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""resolve, pull and json paths of the mas-github and mas-http-index commands."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from library_ioa.plugins.github.cli import main as github_main
from library_ioa.plugins.http_index.cli import main as http_index_main
from library_ioa.plugins.http_index.server import serve_directory, server_url

_spec = importlib.util.spec_from_file_location("github_http", Path(__file__).with_name("github_http.py"))
assert _spec and _spec.loader
_github_http = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_github_http)
GitHubFixture = _github_http.GitHubFixture

SKILL = b"---\nname: pdf-tools\ndescription: pdf\n---\n# pdf\n"
GH = ["--url", "https://github.com/acme/skills", "--local", "--path", "skills"]


def test_github_cli_resolve_pull_and_json(tmp_path: Path, capsys) -> None:
    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    api = fixture.start()
    try:
        base = [*GH, "--api-url", api]
        assert github_main(["list", *base, "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == ["pdf-tools"]
        assert github_main(["resolve", *base, "pdf-tools"]) == 0
        assert "pdf-tools" in capsys.readouterr().out
        assert github_main(["resolve", *base, "--json", "pdf-tools"]) == 0
        assert json.loads(capsys.readouterr().out)["name"] == "pdf-tools"
        assert github_main(["pull", *base, "--dest", str(tmp_path), "pdf-tools"]) == 0
        assert (tmp_path / "pdf-tools" / "SKILL.md").read_bytes() == SKILL
    finally:
        fixture.stop()


def test_http_index_cli_list_and_pull(tmp_path: Path, capsys) -> None:
    site = tmp_path / "site"
    (site / "pdf-tools").mkdir(parents=True)
    (site / "pdf-tools" / "SKILL.md").write_text(
        "---\nname: pdf-tools\ndescription: a skill\nmetadata:\n  version: 1.0.0\n---\nbody\n", encoding="utf-8"
    )
    assert http_index_main(["build", str(site)]) == 0
    capsys.readouterr()
    server = serve_directory(site, port=0)
    try:
        url = server_url(server)
        assert http_index_main(["list", "--url", url, "--local"]) == 0
        assert capsys.readouterr().out.strip() == "pdf-tools"
        assert http_index_main(["list", "--url", url, "--local", "--json", "--query", "pdf"]) == 0
        assert json.loads(capsys.readouterr().out)[0]["name"] == "pdf-tools"
        out = tmp_path / "out"
        assert http_index_main(["pull", "--url", url, "--local", "--dest", str(out), "pdf-tools"]) == 0
        assert (out / "pdf-tools" / "SKILL.md").is_file()
    finally:
        server.shutdown()
