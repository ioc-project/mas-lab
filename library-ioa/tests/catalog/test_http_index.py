#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest
from library_ioa.plugins.http_index.cli import main as http_index_main
from library_ioa.plugins.http_index.index import write_index
from library_ioa.plugins.http_index.server import serve_directory, server_url
from library_ioa.plugins.http_index.source import HttpIndexCatalogSource
from mas.runtime.catalog.errors import Unavailable
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, Resolved, TrustPolicy


def _skill(root: Path, name: str, version: str = "1.0.0") -> None:
    folder = root / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill\nmetadata:\n  version: {version}\n---\nbody\n",
        encoding="utf-8",
    )


def test_client_against_real_server(tmp_path: Path) -> None:
    _skill(tmp_path, "pdf-tools", "1.2.0")
    server = serve_directory(tmp_path, port=0)
    try:
        url = server_url(server)
        config = LibraryConfig(
            id="team",
            protocol="http-index",
            url=url,
            trust=TrustPolicy(local=True, require_digest=False),
        )
        source = HttpIndexCatalogSource(config)
        page = source.list("skill", query="pdf")
        assert page.entries[0].name == "pdf-tools"
        assert page.entries[0].trust.level.value == "none"
        resolved = source.resolve("skill", "pdf-tools", Selector.parse("1.2.0"))
        data = source.fetch(resolved, "SKILL.md")
        assert b"name: pdf-tools" in data
    finally:
        server.shutdown()


def test_fetch_stays_on_the_index_host(tmp_path: Path) -> None:
    _skill(tmp_path, "pdf-tools", "1.2.0")
    server = serve_directory(tmp_path, port=0)
    try:
        url = server_url(server)
        config = LibraryConfig(
            id="team",
            protocol="http-index",
            url=url,
            trust=TrustPolicy(local=True, require_digest=False),
        )
        source = HttpIndexCatalogSource(config)
        resolved = Resolved(
            name="pdf-tools",
            kind="skill",
            version="1.2.0",
            digest="sha256:" + "ab" * 32,
            uri="https://example.com/stolen/",
        )
        with pytest.raises(Unavailable, match="origin"):
            source.fetch(resolved, "SKILL.md")
    finally:
        server.shutdown()


def test_cli_build_writes_index(tmp_path: Path) -> None:
    _skill(tmp_path, "one")
    assert http_index_main(["build", str(tmp_path)]) == 0
    assert (tmp_path / "index.json").is_file()
    write_index(tmp_path)
