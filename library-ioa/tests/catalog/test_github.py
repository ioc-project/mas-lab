#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
import importlib.util
from pathlib import Path
from pathlib import Path as _Path

import pytest
from library_ioa.plugins.github.cli import main as github_main
from library_ioa.plugins.github.source import GitHubCatalogSource
from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import LibraryConfig, TrustPolicy

_spec = importlib.util.spec_from_file_location("github_http", _Path(__file__).with_name("github_http.py"))
assert _spec and _spec.loader
_github_http = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_github_http)
GitHubFixture = _github_http.GitHubFixture

SKILL = b"---\nname: pdf-tools\ndescription: pdf\n---\n# pdf\n"


def _config(api: str) -> LibraryConfig:
    return LibraryConfig(
        id="team",
        protocol="github",
        url="https://github.com/acme/skills",
        api_url=api,
        path="skills",
        ref="main",
        trust=TrustPolicy(local=True, require_digest=False),
    )


def test_github_list_resolve_etag(tmp_path: Path) -> None:
    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL}, tags=["1.2.0", "1.1.0"], etag='"v1"')
    api = fixture.start()
    try:
        source = GitHubCatalogSource(_config(api))
        page = source.list("skill", query="pdf")
        assert [e.name for e in page.entries] == ["pdf-tools"]
        resolved = source.resolve("skill", "pdf-tools", Selector.parse("1.2.0"))
        assert resolved.name == "pdf-tools"
        assert source.fetch(resolved, "SKILL.md").startswith(b"---")
        assert source.changed(resolved) is False
        fixture.set_tree({"skills/pdf-tools/SKILL.md": SKILL + b"x"}, etag='"v2"')
        assert source.changed(resolved) is True
    finally:
        fixture.stop()


def test_github_rate_limit_is_reported(monkeypatch) -> None:
    from mas.runtime.catalog.errors import Unavailable

    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    fixture.rate_limited = True
    monkeypatch.setattr("library_ioa.plugins.github.client.time.sleep", lambda _s: None)
    api = fixture.start()
    try:
        source = GitHubCatalogSource(_config(api))
        with pytest.raises(Unavailable, match="429"):
            source.list("skill")
        assert fixture.hits >= 1
    finally:
        fixture.stop()


def test_github_rename_still_resolves() -> None:
    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    api = fixture.start()
    try:
        source = GitHubCatalogSource(_config(api))
        first = source.resolve("skill", "pdf-tools", Selector.parse("latest"))
        fixture.set_tree({".agents/skills/pdf-tools/SKILL.md": SKILL}, etag='"moved"')
        moved = source.resolve("skill", "pdf-tools", Selector.parse("latest"))
        assert first.name == moved.name == "pdf-tools"
        assert source.fetch(moved, "SKILL.md").startswith(b"---")
    finally:
        fixture.stop()


def test_github_tag_move_changes_digest() -> None:
    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL}, tags=["1.2.0"])
    api = fixture.start()
    try:
        source = GitHubCatalogSource(_config(api))
        before = source.resolve("skill", "pdf-tools", Selector.parse("latest"))
        assert before.version == "1.2.0"
        fixture.tags = ["1.3.0", "1.2.0"]
        fixture.set_tree({"skills/pdf-tools/SKILL.md": SKILL + b"# 1.3\n"}, etag='"v13"')
        after = source.resolve("skill", "pdf-tools", Selector.parse("latest"))
        assert after.version == "1.3.0"
        assert after.digest != before.digest
    finally:
        fixture.stop()


def test_github_resolve_honours_the_file_size_cap() -> None:
    from mas.runtime.catalog.errors import PathUnsafe

    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    api = fixture.start()
    try:
        config = _config(api)
        config = LibraryConfig(
            id=config.id,
            protocol=config.protocol,
            url=config.url,
            api_url=config.api_url,
            path=config.path,
            ref=config.ref,
            trust=TrustPolicy(local=True, require_digest=False, max_file_bytes=10),
        )
        source = GitHubCatalogSource(config)

        def _must_not_download(*_args: object, **_kwargs: object) -> bytes:
            raise AssertionError("resolve must refuse from the tree size, not after download")

        source.client.file_bytes = _must_not_download  # type: ignore[method-assign]
        with pytest.raises(PathUnsafe, match="bytes"):
            source.resolve("skill", "pdf-tools", Selector.parse("latest"))
    finally:
        fixture.stop()


def test_github_list_refuses_a_cursor_that_is_not_an_offset() -> None:
    from mas.runtime.catalog.errors import NotFound

    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    api = fixture.start()
    try:
        source = GitHubCatalogSource(_config(api))
        with pytest.raises(NotFound, match="cursor"):
            source.list("skill", cursor="not-a-page")
    finally:
        fixture.stop()


def test_github_cli_list(tmp_path: Path, capsys) -> None:
    fixture = GitHubFixture({"skills/pdf-tools/SKILL.md": SKILL})
    api = fixture.start()
    try:
        assert (
            github_main(
                ["list", "--url", "https://github.com/acme/skills", "--api-url", api, "--local", "--path", "skills"]
            )
            == 0
        )
        assert "pdf-tools" in capsys.readouterr().out
    finally:
        fixture.stop()
