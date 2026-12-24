#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from click.testing import CliRunner
from library_ioa.plugins.http_index.server import serve_directory, server_url
from mas.ctl.cli.main import app
from mas.ctl.library.lock import ArtifactLock, LockEntry, write_lock


def _skill(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill\n---\nbody\n",
        encoding="utf-8",
    )


def test_library_help_is_listed() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["library", "--help"])
    assert result.exit_code == 0
    assert "pull" in result.output


def test_library_ls_and_pull(tmp_path: Path, monkeypatch) -> None:
    hosted = tmp_path / "hosted"
    hosted.mkdir()
    _skill(hosted, "pdf-tools")
    server = serve_directory(hosted, port=0)
    infra = tmp_path / "infra.yaml"
    infra.write_text(
        "apiVersion: infra/v1\nkind: ArtifactLibraryRegistry\nmetadata: {name: libs}\n"
        "spec:\n  libraries:\n    - id: team\n      protocol: http-index\n"
        f"      url: {server_url(server)}\n      kinds: [skill]\n"
        "      trust: {local: true, require_digest: false}\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    try:
        listed = runner.invoke(app, ["library", "ls", "--infra-ref", str(infra), "--source", "team"])
        assert listed.exit_code == 0, listed.output
        assert "pdf-tools" in listed.output
        pulled = runner.invoke(app, ["library", "pull", "@team/pdf-tools", "--infra-ref", str(infra)])
        assert pulled.exit_code == 0, pulled.output
        assert (tmp_path / "mas.lock.yaml").is_file()
        xdg_lock = tmp_path / "xdg-config" / "mas" / "mas.lock.yaml"
        assert not xdg_lock.is_file()
    finally:
        server.shutdown()


def test_validate_states_locked_unlocked_and_updated(tmp_path: Path) -> None:
    from mas.ctl.library.lock import ArtifactLock, LockEntry, write_lock
    from mas.ctl.library.validate import is_error, report_states

    digest = "sha256:" + "ab" * 32
    newer = "sha256:" + "cd" * 32
    write_lock(
        tmp_path / "mas.lock.yaml",
        ArtifactLock(
            artifacts=[LockEntry("team", "skill", "pdf-tools", "latest", "1.2.0", digest)],
        ),
    )
    locked = report_states(
        refs=["@team/pdf-tools"],
        configs=[],
        workspace=tmp_path,
        check_updates=False,
        offline=False,
        strict=False,
    )
    assert locked[0].state == "locked"
    unlocked = report_states(
        refs=["@ghost/pdf-tools"],
        configs=[],
        workspace=tmp_path,
        check_updates=False,
        offline=False,
        strict=False,
    )
    assert unlocked[0].state == "unlocked"
    assert is_error(unlocked[0], strict=True)

    class _Source:
        def resolve(self, kind, name, selector):
            from mas.runtime.catalog.types import Resolved

            return Resolved(name=name, kind=kind, version="1.3.0", digest=newer, selector=str(selector))

        def changed(self, resolved) -> bool:
            return True

    class _Config:
        id = "team"

    import mas.runtime.catalog.plugins as plugins

    original = plugins.catalog_source
    plugins.catalog_source = lambda config, **kwargs: _Source()
    try:
        updated = report_states(
            refs=["@team/pdf-tools"],
            configs=[_Config()],
            workspace=tmp_path,
            check_updates=True,
            offline=False,
            strict=False,
        )
    finally:
        plugins.catalog_source = original
    assert updated[0].state == "updated-upstream"
    assert is_error(updated[0], strict=True)
    assert not is_error(updated[0], strict=False)


def test_validate_without_check_updates_does_not_call_source(tmp_path: Path, monkeypatch) -> None:
    from mas.ctl.library.lock import ArtifactLock, LockEntry, write_lock
    from mas.ctl.library.validate import report_states

    digest = "sha256:" + "ab" * 32
    write_lock(
        tmp_path / "mas.lock.yaml",
        ArtifactLock(artifacts=[LockEntry("team", "skill", "pdf-tools", "latest", "1.2.0", digest)]),
    )

    def _boom(*_a, **_k):
        raise AssertionError("catalog_source must not run without --check-updates")

    monkeypatch.setattr("mas.runtime.catalog.plugins.catalog_source", _boom)
    states = report_states(
        refs=["@team/pdf-tools"],
        configs=[],
        workspace=tmp_path,
        check_updates=False,
        offline=False,
        strict=False,
    )
    assert states[0].state == "locked"


def test_lock_write_round_trip_used_by_pull(tmp_path: Path) -> None:
    digest = "sha256:" + "ab" * 32
    lock = ArtifactLock(artifacts=[])
    lock.upsert(LockEntry("team", "skill", "pdf-tools", "latest", "1.2.0", digest))
    path = tmp_path / "mas.lock.yaml"
    write_lock(path, lock)
    assert "pdf-tools" in path.read_text(encoding="utf-8")
