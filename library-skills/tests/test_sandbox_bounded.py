#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A script's output is cut at a bound, and a script stopped at its timeout takes its children with it."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest
from sandbox import run_script
from sandbox.runner import run_bounded


def test_output_is_cut_with_a_marker():
    code, out, err = run_bounded(
        [sys.executable, "-c", "import sys; sys.stdout.write('x' * 5000); sys.stderr.write('y' * 10)"],
        timeout=20,
        max_stream_bytes=1000,
    )
    assert code == 0
    assert out.startswith("x" * 1000) and "[output cut: 4000 more bytes not kept]" in out
    assert err == "y" * 10


def test_run_script_cuts_a_flood(tmp_path: Path):
    script = tmp_path / "flood.py"
    script.write_text("import sys\nfor _ in range(8):\n    sys.stdout.write('x' * 1024 * 1024)\n", encoding="utf-8")
    result = run_script(script, cwd=tmp_path, timeout=30)
    assert result.ok
    assert len(result.stdout) < 1024 * 1024 + 200
    assert "[output cut:" in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_children_of_a_timed_out_script_are_stopped(tmp_path: Path):
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "spawn.py"
    script.write_text(
        "import os, subprocess, sys, time\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'],\n"
        "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "open(os.environ['PIDFILE'], 'w').write(str(c.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    result = run_script(script, cwd=tmp_path, timeout=2, env_extra={"PIDFILE": str(pidfile)})
    assert result.exit_code == 124
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    pytest.fail("the child of a stopped script is still running")


@pytest.mark.skipif(sys.platform == "win32", reason="setrlimit is POSIX")
def test_a_spec_can_lower_the_cpu_limit_of_a_script(tmp_path: Path):
    from sandbox.runner import tool_limits

    one = {"MAS_TOOL_CPU_LIMIT_S": "1", "MAS_TOOL_MEMORY_LIMIT_MB": "128"}
    assert tool_limits() == (60, 512 * 1024 * 1024)
    assert tool_limits(one) == (1, 128 * 1024 * 1024)
    script = tmp_path / "spin.py"
    script.write_text("while True:\n    pass\n", encoding="utf-8")
    started = time.monotonic()
    result = run_script(script, cwd=tmp_path, timeout=30, env_extra=one)
    assert not result.ok and time.monotonic() - started < 20  # killed by the CPU limit, not the timeout
    assert tool_limits({"MAS_TOOL_CPU_LIMIT_S": "9999", "MAS_TOOL_MEMORY_LIMIT_MB": "99999"}) == (
        60,
        512 * 1024 * 1024,
    )  # never raised
    assert tool_limits({"MAS_TOOL_CPU_LIMIT_S": "soon"}) == (60, 512 * 1024 * 1024)


def test_the_limits_of_a_session_come_from_its_own_spec():
    from types import SimpleNamespace

    from mas.library.skills.plugins.sk_shell import _tool_limit_env
    from mas.runtime.contracts.session_handles import SessionHandles

    def ctx(spec):
        return SimpleNamespace(handles=SessionHandles(current_spec=spec))

    assert _tool_limit_env(None) == {}
    spec = {"governance": [{"resource_limit": {"max_cpu_s": 9, "tool_max_cpu_s": 7, "tool_max_memory_mb": 64}}]}
    with_limits = _tool_limit_env(ctx(spec))
    assert with_limits == {"MAS_TOOL_CPU_LIMIT_S": "7", "MAS_TOOL_MEMORY_LIMIT_MB": "64"}
    assert _tool_limit_env(ctx({"governance": []})) == {}  # another session's spec has none


class _Broken:
    """A pipe end that fails whenever it is read from or written to."""

    def read(self, _n: int = -1):
        raise ValueError("closed")

    def write(self, _data):
        raise OSError("broken pipe")

    def close(self):
        raise OSError("broken pipe")


def test_a_pipe_that_fails_ends_the_drain_and_the_feed_quietly():
    # kills: a closed pipe raising out of the reader or writer thread
    from sandbox.runner import _drain, _feed

    kept, dropped = bytearray(), [0]
    _drain(_Broken(), 10, kept, dropped)
    assert bytes(kept) == b"" and dropped == [0]

    class Proc:
        stdin = _Broken()

    _feed(Proc(), b"data")  # no exception


def test_a_timeout_kills_the_group_and_raises(tmp_path: Path):
    # kills: a script past its timeout left running, or the timeout swallowed
    import subprocess

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert time.monotonic() - started < 20


def test_a_group_that_cannot_be_signalled_is_killed_directly(monkeypatch: pytest.MonkeyPatch):
    # kills: a refused killpg leaving the script alive after the timeout
    import subprocess

    import sandbox.runner as runner

    def refused(*_a, **_k):
        raise PermissionError("no")

    monkeypatch.setattr(runner.os, "killpg", refused)
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)

    killed: list[bool] = []
    real_kill = subprocess.Popen.kill

    def kill_refused(self):
        killed.append(True)
        real_kill(self)
        raise OSError("already gone")

    monkeypatch.setattr(subprocess.Popen, "kill", kill_refused)
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert killed


def test_an_interrupt_while_waiting_kills_the_group(monkeypatch: pytest.MonkeyPatch):
    # kills: an interrupted wait (cancelled run) leaving the script running
    import subprocess

    def interrupted(self, timeout=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_bounded([sys.executable, "-c", "import time; time.sleep(60)"], timeout=5)


def test_an_infinite_limit_lowers_nothing_and_does_not_crash():
    # kills: float('inf') passing the >= 1 check and int(inf) raising OverflowError out of tool_limits
    from sandbox.runner import tool_limits

    for raw in ("inf", "Infinity", "1e999"):
        assert tool_limits({"MAS_TOOL_CPU_LIMIT_S": raw, "MAS_TOOL_MEMORY_LIMIT_MB": raw}) == (60, 512 * 1024 * 1024)


def test_carriage_returns_become_newlines_as_text_mode_did():
    code, out, _ = run_bounded(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\rc')"], timeout=20
    )
    assert code == 0 and out == "a\nb\nc"


def test_stdin_is_closed_when_the_write_fails():
    # kills: a stdin pipe end left open when the write raised
    from sandbox.runner import _feed

    class Stdin:
        closed = False

        def write(self, data: bytes) -> None:
            raise BrokenPipeError

        def close(self) -> None:
            self.closed = True

    proc = type("P", (), {"stdin": Stdin()})()
    _feed(proc, b"x")  # type: ignore[arg-type]
    assert proc.stdin.closed


def test_the_output_pipes_are_closed_after_a_run(monkeypatch: pytest.MonkeyPatch):
    # kills: stdout and stderr pipe ends leaked on every script run
    import subprocess

    made: list[subprocess.Popen] = []
    real = subprocess.Popen

    class Spy(real):  # type: ignore[valid-type,misc]
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    run_bounded([sys.executable, "-c", "print(1)"], timeout=20)
    assert made and all(p.stdout.closed and p.stderr.closed and p.stdin.closed for p in made)


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_a_background_process_left_by_a_finished_script_is_killed(tmp_path: Path):
    # kills: a script that exits normally leaving what it started running
    pidfile = tmp_path / "pid"
    code = (
        "import subprocess, sys\n"
        f"p = subprocess.Popen(['sleep', '60'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
    )
    code_, _, _ = run_bounded([sys.executable, "-c", code], timeout=20)
    pid = int(pidfile.read_text())
    for _ in range(60):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("the background process of a finished script is still running")
