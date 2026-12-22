#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``confined`` execute sandbox: the OS stops a body from writing outside its root; no backend, no sandbox."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from mas.library.standard.plugins.sandbox import confined
from mas.library.standard.plugins.sandbox.confined import ConfinedSandbox, SandboxTimeout, SandboxUnavailable
from mas.runtime import hostenv
from mas.runtime.contracts.sandbox import sandbox_from_row

needs_backend = pytest.mark.skipif(confined._backend() is None, reason="no OS write-confinement backend here")


def test_a_ci_runner_has_a_backend() -> None:
    """On a GitHub Linux runner Landlock exists; a silent skip of every test below would hide a broken sandbox."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("only a CI runner is promised a backend")
    assert confined._backend() is not None, "no confinement backend on this runner; the checks below would all skip"


def _write(path: Path) -> None:
    path.write_text("x", encoding="utf-8")


class _Evil:
    """A returned object that would run code in whoever unpickles it."""

    def __init__(self, marker: str) -> None:
        self.marker = marker

    def __reduce__(self) -> tuple:
        return (Path(self.marker).write_text, ("x",))


def _gone(pid: int) -> bool:
    import time

    for _ in range(60):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            os.waitpid(pid, os.WNOHANG)  # a child of this process that is dead but not yet reaped
        except ChildProcessError:
            pass
        time.sleep(0.05)
    return False


@needs_backend
class TestConfined:
    def test_declares_confinement_and_backend(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "root")
        assert sb.confines_writes is True and sb.name == "confined" and sb.backend in {"seatbelt", "landlock"}

    def test_write_inside_works_and_host_is_untouched(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "root")
        host = os.getcwd()
        got = sb.run(lambda: (_write(Path("in.txt")), os.getcwd(), hostenv.get("MAS_EXECUTE_ROOT"))[1:])
        assert Path(got[0]).resolve() == (tmp_path / "root").resolve()
        assert (tmp_path / "root" / "in.txt").read_text() == "x"
        assert os.getcwd() == host and hostenv.get("MAS_EXECUTE_ROOT") != str(tmp_path / "root")

    def test_write_outside_is_refused(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "root")
        target = tmp_path / "outside.txt"
        with pytest.raises(PermissionError):
            sb.run(lambda: _write(target))
        assert not target.exists()

    def test_escape_through_dotdot_is_refused(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "root")
        with pytest.raises(PermissionError):
            sb.run(lambda: _write(Path("..") / "escaped.txt"))
        assert not (tmp_path / "escaped.txt").exists()

    def test_escape_through_symlink_is_refused(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        sb = ConfinedSandbox(tmp_path / "root")
        (tmp_path / "root" / "link").symlink_to(outside)  # planted by the host, or by an earlier call
        with pytest.raises(PermissionError):
            sb.run(lambda: _write(Path("link") / "escaped.txt"))
        assert not (outside / "escaped.txt").exists()

    def test_body_cannot_create_a_symlink_that_escapes(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        sb = ConfinedSandbox(tmp_path / "root")

        def body() -> None:
            Path("hop").symlink_to(outside)
            _write(Path("hop") / "escaped.txt")

        with pytest.raises(PermissionError):
            sb.run(body)
        assert not (outside / "escaped.txt").exists()

    async def test_async_door_confines_too(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "root")
        target = tmp_path / "outside.txt"

        async def bad() -> None:
            _write(target)

        async def good() -> str:
            _write(Path("a.txt"))
            return "done"

        with pytest.raises(PermissionError):
            await sb.arun(bad)
        assert await sb.arun(good) == "done"
        assert not target.exists() and (tmp_path / "root" / "a.txt").exists()

    def test_timeout_kills_the_body(self, tmp_path: Path) -> None:
        import time

        sb = ConfinedSandbox(tmp_path / "root", timeout_s=0.5)
        assert sb.limits == {"timeout_s": 0.5}
        with pytest.raises(SandboxTimeout):
            sb.run(lambda: time.sleep(10))

    def test_timeout_kills_what_the_body_started_too(self, tmp_path: Path) -> None:
        # kills: a timeout that kills only the body's pid and leaves its subprocess running
        import subprocess
        import time

        def body() -> None:
            p = subprocess.Popen(["sleep", "30"])
            Path("pid").write_text(str(p.pid), encoding="utf-8")
            time.sleep(30)

        sb = ConfinedSandbox(tmp_path / "root", timeout_s=1.0)
        with pytest.raises(SandboxTimeout):
            sb.run(body)
        assert _gone(int((tmp_path / "root" / "pid").read_text()))

    async def test_cancelling_the_call_kills_the_child(self, tmp_path: Path) -> None:
        # kills: a cancelled await that leaves the body running to the end
        import asyncio
        import time

        async def body() -> None:
            Path("pid").write_text(str(os.getpid()), encoding="utf-8")
            time.sleep(30)

        sb = ConfinedSandbox(tmp_path / "root")
        task = asyncio.ensure_future(sb.arun(body))
        pidfile = tmp_path / "root" / "pid"
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _gone(int(pidfile.read_text()))

    def test_limits_are_always_a_dict(self, tmp_path: Path) -> None:
        assert ConfinedSandbox(tmp_path / "a").limits == {}
        assert ConfinedSandbox(tmp_path / "b", timeout_s=2).limits == {"timeout_s": 2.0}

    def test_an_object_that_runs_code_when_unpickled_does_not_run_in_the_parent(self, tmp_path: Path) -> None:
        # kills: pickle.loads of the child's bytes in the unconfined parent
        marker = tmp_path / "pwned"
        sb = ConfinedSandbox(tmp_path / "root")
        got = sb.run(lambda: _Evil(str(marker)))
        assert isinstance(got, str) and not marker.exists()

    def test_an_exception_the_host_does_not_know_comes_back_as_a_runtime_error(self, tmp_path: Path) -> None:
        class Mine(Exception):
            pass

        def body() -> None:
            raise Mine("x")

        with pytest.raises(RuntimeError, match="Mine"):
            ConfinedSandbox(tmp_path / "root").run(body)

    def test_selectable_through_a_sandbox_row(self, tmp_path: Path) -> None:
        sb = sandbox_from_row({"plugin": "confined", "root": "box"}, base_dir=tmp_path)
        assert isinstance(sb, ConfinedSandbox) and sb.confines_writes is True and (tmp_path / "box").is_dir()


def test_missing_backend_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(confined, "_backend", lambda: None)
    with pytest.raises(SandboxUnavailable, match="will not run unconfined"):
        ConfinedSandbox(tmp_path / "root")
    with pytest.raises(SandboxUnavailable):
        sandbox_from_row({"plugin": "confined"}, base_dir=tmp_path)


def test_backend_that_cannot_apply_never_runs_the_body(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_root: Path) -> None:
        raise SandboxUnavailable("kernel said no")

    monkeypatch.setattr(confined, "_backend", lambda: ("broken", broken))
    ran: list[int] = []
    sb = ConfinedSandbox(tmp_path / "root")
    with pytest.raises(SandboxUnavailable, match="kernel said no"):
        sb.run(lambda: ran.append(1))
    assert not ran
    # the body runs in the child: the proof is that nothing was written either
    target = tmp_path / "w.txt"
    with pytest.raises(SandboxUnavailable):
        sb.run(lambda: _write(target))
    assert not target.exists()


def test_windows_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(confined.os, "name", "nt")
    assert confined._backend() is None
    with pytest.raises(SandboxUnavailable):
        ConfinedSandbox(tmp_path / "root")


@needs_backend
class TestDenyRead:
    def test_a_denied_path_cannot_be_read_but_root_and_the_rest_can(self, tmp_path: Path) -> None:
        secret = tmp_path / "secret"
        secret.mkdir()
        (secret / "key.txt").write_text("hunter2", encoding="utf-8")
        (tmp_path / "open.txt").write_text("fine", encoding="utf-8")
        sb = ConfinedSandbox(tmp_path / "root", deny_read=[str(secret)])
        (tmp_path / "root" / "mine.txt").write_text("m", encoding="utf-8")
        assert sb.run(lambda: Path(tmp_path / "open.txt").read_text(encoding="utf-8")) == "fine"
        assert sb.run(lambda: Path("mine.txt").read_text(encoding="utf-8")) == "m"
        with pytest.raises(PermissionError):
            sb.run(lambda: (secret / "key.txt").read_text(encoding="utf-8"))
        with pytest.raises(PermissionError):
            sb.run(lambda: os.listdir(secret))

    def test_a_root_under_a_denied_path_stays_readable(self, tmp_path: Path) -> None:
        sb = ConfinedSandbox(tmp_path / "inner" / "root", deny_read=[str(tmp_path / "inner")])
        (tmp_path / "inner" / "root" / "f.txt").write_text("ok", encoding="utf-8")
        assert sb.run(lambda: Path("f.txt").read_text(encoding="utf-8")) == "ok"


def test_the_row_passes_the_plugin_its_params(tmp_path: Path) -> None:
    if confined._backend() is None:
        pytest.skip("no backend")
    spec = {"plugin": "confined", "root": "box", "params": {"timeout_s": 2, "deny_read": [str(tmp_path / "s")]}}
    sb = sandbox_from_row(spec, base_dir=tmp_path)
    assert sb.confines_reads is True and sb.limits == {"timeout_s": 2.0}
    with pytest.raises(ValueError, match="does not take"):
        sandbox_from_row({"plugin": "confined", "params": {"nope": 1}}, base_dir=tmp_path)
