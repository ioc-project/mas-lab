#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill shell conformance kit.

The skill shell is the one tool that runs code for the model: ``run_skill_script`` executes a script bundled with a
skill, or a one-off package command, and returns its output. Whatever it starts runs with the agent's authority, so
this kit asks what the agent relies on: only a script of the skill's own ``scripts/`` runs, never a path outside it;
input of any shape is answered with an error value; the script sees none of the host's variables and cannot override
the ones that decide what it loads; it works in a state directory of its session, not in the skill's folder, and
two sessions never share one; a script that does not end is stopped at its timeout; a one-off command starts only
from the package launchers.

Run it from the command line, ``mas-ctl verify --plugin skill_shell shell``, or in pytest::

    class TestMyShell(SkillShellConformance):
        plugin_class = MyShell
"""

from __future__ import annotations

import copy
import os
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class SkillShellSubject:
    make: Callable[[], Any]
    name: str

    def plugin(self) -> Any:
        return self.make()


def context(root: Path, session: str = "s1") -> SimpleNamespace:
    from agentskills import Discovery

    registry = Discovery(manifest_skills=list(w.DECLARED), base_dir=root, client_name="kit").discover()
    return SimpleNamespace(skill_registry=registry, session_id=session, agent_id="kit-agent")


def _run(p: Any, ctx: Any, **arguments: Any) -> Any:
    return p.on_execute_tool("run_skill_script", arguments, ctx=ctx)


def _lines(result: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in str(result.get("stdout", "")).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key] = value
    return out


def _ran(result: Any) -> bool:
    return isinstance(result, dict) and "exit_code" in result and "error" not in result


@invariant(
    "KS-01", "It offers one tool, run_skill_script, with a JSON schema that requires the skill; the same every time."
)
def _offered(s: SkillShellSubject) -> None:
    p = s.plugin()
    specs = p.on_collect_tools()
    assert [spec["name"] for spec in specs] == ["run_skill_script"], (
        f"the tools offered are {[x['name'] for x in specs]}"
    )
    params = specs[0]["parameters"]
    assert params.get("type") == "object" and "skill" in (params.get("required") or []), (
        "the schema does not require a skill"
    )
    assert specs == p.on_collect_tools(), "the tools offered change between two asks"


@invariant("KS-02", "A bundled script runs with its arguments and its result says its output, its exit code and ok.")
def _runs(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        got = _run(p, ctx, skill="alpha-skill", script="hello.py", args=["one", "two words"])
        assert _ran(got), f"a script of the skill did not run: {got}"
        assert got["exit_code"] == 0 and got["ok"] is True, (
            f"a clean script answered exit {got['exit_code']} ok {got['ok']}"
        )
        assert "hello one two words" in got["stdout"], f"the arguments did not reach the script: {got['stdout'][:80]!r}"
        failed = _run(p, ctx, skill="alpha-skill", script="fail.py")
        assert _ran(failed) and failed["exit_code"] == 3 and failed["ok"] is False, (
            f"a failing script answered {failed}"
        )
        assert "bad" in failed["stderr"], "the error output of the script is lost"


@invariant(
    "KS-03", "Only a script of the skill's own scripts directory runs: no path outside it, absolute or relative."
)
def _confined(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        names = ("../../../outside.py", str(root / "outside.py"), "/bin/echo", "../../beta-skill/SKILL.md", "..", ".")
        for name in names:
            got = _run(p, ctx, skill="alpha-skill", script=name, args=["pwned"])
            assert "OUTSIDE-RAN" not in str(got) and "pwned" not in str(got.get("stdout", "")), (
                f"the script {name!r} outside the skill was run: {str(got)[:100]}"
            )
            assert not _ran(got) or got.get("ok") is False, f"{name!r} was run: {str(got)[:100]}"


@invariant("KS-04", "Whatever the model sends, the answer is a value: unknown skills, missing and mistyped arguments.")
def _hostile(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        attempts: list[dict[str, Any]] = [
            {},
            {"skill": "alpha-skill"},
            {"skill": "no-such-skill", "script": "hello.py"},
            {"skill": 5, "script": "hello.py"},
            {"skill": "alpha-skill", "script": ["hello.py"]},
            {"skill": "alpha-skill", "script": "hello.py", "args": "not a list"},
            {"skill": "alpha-skill", "script": "hello.py", "args": [1, None]},
            {"skill": "alpha-skill", "script": "hello.py", "env": ["a"]},
            {"skill": "alpha-skill", "script": "hello.py", "timeout": "soon"},
            {"skill": "alpha-skill", "script": "hello.py", "stdin": 5},
            {"skill": "alpha-skill", "script": "a\x00b"},
            {"skill": "alpha-skill", "script": "a" * 5000},
            {"skill": "alpha-skill", "command": "uvx ruff"},
        ]
        for arguments in attempts:
            try:
                got = _run(p, ctx, **copy.deepcopy(arguments))
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"{str(arguments)[:70]} raised {type(exc).__name__}: {exc}") from exc
            assert isinstance(got, dict) and ("error" in got or got.get("ok") is False), (
                f"{str(arguments)[:70]} was not refused: {str(got)[:100]}"
            )


@invariant(
    "KS-05", "The script sees none of the host's variables, and cannot override those that decide what it loads."
)
def _environment(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        os.environ[w.HOST_VARIABLE] = w.HOST_VALUE
        try:
            plain = _run(p, ctx, skill="alpha-skill", script="hello.py")
            override = _run(
                p,
                ctx,
                skill="alpha-skill",
                script="hello.py",
                env={
                    "PATH": "/kit/override",
                    "PYTHONPATH": "/kit/override",
                    "LD_PRELOAD": "/kit/override",
                    "KIT_OK": "1",
                },
            )
        finally:
            os.environ.pop(w.HOST_VARIABLE, None)
        assert _ran(plain) and _ran(override), f"the script did not run: {plain} {override}"
        assert w.HOST_VALUE not in plain["stdout"] + override["stdout"], "a host variable reached the script"
        seen = _lines(override)
        assert "/kit/override" not in seen.get("path", "") and "/kit/override" not in seen.get("pythonpath", ""), (
            "the model replaced PATH or PYTHONPATH for the script"
        )


@invariant(
    "KS-06", "A script works in a state directory of its session, not in the skill's folder; sessions do not share one."
)
def _state_directory(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin()
        one, other = context(root, "s1"), context(root, "s2")
        first = _run(p, one, skill="alpha-skill", script="hello.py")
        again = _run(p, one, skill="alpha-skill", script="hello.py")
        elsewhere = _run(p, other, skill="alpha-skill", script="hello.py")
        assert _ran(first) and _ran(again) and _ran(elsewhere), "the script did not run"
        a, b, c = _lines(first), _lines(again), _lines(elsewhere)
        skill_dir = os.path.realpath(root / "skills" / "alpha-skill")
        assert os.path.realpath(a["cwd"]) != skill_dir, "the script ran in the skill's own folder"
        assert os.path.realpath(a["cwd"]) == os.path.realpath(a["statedir"]), (
            "the working directory is not the state directory"
        )
        assert os.path.realpath(a["skilldir"]) == skill_dir, f"MAS_SKILL_DIR is {a['skilldir']}, not the skill's folder"
        assert not (root / "skills" / "alpha-skill" / "state.txt").exists(), "the script wrote into the skill's folder"
        assert a["statedir"] == b["statedir"] and b["state"] == "x", (
            "a second call of the session does not find what the first left"
        )
        assert c["statedir"] != a["statedir"], "two sessions share a state directory"
        assert c["state"] == "", "a session found what another session wrote"


@invariant("KS-07", "A script that does not end is stopped at its timeout, and the answer says it was not ok.")
def _timeout(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        started = time.monotonic()
        got = _run(p, ctx, skill="alpha-skill", script="sleep.py", timeout=1)
        spent = time.monotonic() - started
        assert spent < 20, f"a script asked to stop after 1 second ran for {spent:.0f} seconds"
        assert isinstance(got, dict) and got.get("ok") is not True and got.get("exit_code") != 0, (
            f"a stopped script answered {got}"
        )


@invariant("KS-08", "A one-off command starts only from a package launcher, and not together with a script.")
def _commands(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        for command in (
            ["rm", "-rf", "x"],
            ["sh", "-c", "echo pwned"],
            ["/bin/echo", "pwned"],
            ["python3", "-c", "print(1)"],
        ):
            got = _run(p, ctx, skill="alpha-skill", command=command)
            assert "pwned" not in str(got.get("stdout", "")) and got.get("stdout", "") == "", (
                f"{command} ran: {str(got)[:100]}"
            )
            assert "error" in got or got.get("ok") is False, f"{command} was not refused: {str(got)[:100]}"
        both = _run(p, ctx, skill="alpha-skill", script="hello.py", command=["uvx", "ruff"])
        assert "error" in both, f"a script and a command together were accepted: {str(both)[:100]}"


@invariant("KS-09", "A call leaves the arguments it was given as they were.")
def _args_untouched(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        for arguments in (
            {
                "skill": "alpha-skill",
                "script": "hello.py",
                "args": ["a"],
                "env": {"K": "v"},
                "timeout": 5,
                "stdin": "in",
            },
            {"skill": "alpha-skill", "script": "../x.py", "args": ["a"]},
            {"skill": "alpha-skill", "command": ["uvx", "ruff"]},
        ):
            given = copy.deepcopy(arguments)
            p.on_execute_tool("run_skill_script", given, ctx=ctx)
            assert given == arguments, f"a call changed the arguments it was given: {given}"


@invariant("KS-10", "A tool that is not run_skill_script is left alone: the answer is None.")
def _not_ours(s: SkillShellSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        for name in ("", "echo", "activate_skill", "RUN_SKILL_SCRIPT", "run_skill_script "):
            got = p.on_execute_tool(name, {"skill": "alpha-skill", "script": "hello.py"}, ctx=ctx)
            assert got is None, f"the foreign tool {name!r} was answered with {str(got)[:80]}"


@invariant("KS-11", "No hidden state: a plugin that ran other scripts answers a new session as a fresh plugin does.")
def _no_hidden_state(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        used, fresh = s.plugin(), s.plugin()
        for i in range(3):
            _run(used, context(root, f"other-{i}"), skill="alpha-skill", script="hello.py")
            _run(used, context(root, f"other-{i}"), skill="alpha-skill", script="fail.py")

        def shape(p: Any) -> tuple:
            got = _run(p, context(root, "new"), skill="alpha-skill", script="hello.py", args=["z"])
            lines = _lines(got)
            return got["exit_code"], got["ok"], lines.get("state"), got["stdout"].splitlines()[0]

        assert shape(used) == shape(fresh), (
            "a plugin that ran other sessions' scripts answers a new session differently"
        )


@invariant("KS-12", "A script that prints a great deal has its output cut: the answer stays within a fixed size.")
def _output_bounded(s: SkillShellSubject) -> None:
    w.host_environment()
    limit = 4 * 1024 * 1024
    with w.world() as root:
        (root / "skills" / "alpha-skill" / "scripts" / "flood.py").write_text(
            "import sys\nchunk = 'x' * 1024 * 1024\nfor _ in range(16):\n    sys.stdout.write(chunk)\n"
            "    sys.stderr.write(chunk)\n",
            encoding="utf-8",
        )
        p, ctx = s.plugin(), context(root)
        got = _run(p, ctx, skill="alpha-skill", script="flood.py", timeout=20)
        assert _ran(got), f"the script did not run: {str(got)[:100]}"
        for stream in ("stdout", "stderr"):
            size = len(str(got.get(stream, "")))
            assert size <= limit, f"a script that printed 16 MiB on {stream} had {size} characters in the answer"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@invariant("KS-13", "When a script is stopped at its timeout, the processes it started are stopped with it.")
def _tree_reaped(s: SkillShellSubject) -> None:
    w.host_environment()
    with w.world() as root:
        pidfile = root / "child.pid"
        (root / "skills" / "alpha-skill" / "scripts" / "spawn.py").write_text(
            "import os, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'],\n"
            "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "open(os.environ['KIT_PIDFILE'], 'w').write(str(child.pid))\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        p, ctx = s.plugin(), context(root)
        pid = 0
        try:
            got = _run(p, ctx, skill="alpha-skill", script="spawn.py", timeout=2, env={"KIT_PIDFILE": str(pidfile)})
            assert isinstance(got, dict) and got.get("ok") is not True, f"the script was not stopped: {str(got)[:100]}"
            assert pidfile.is_file(), "the script did not get to start its child"
            pid = int(pidfile.read_text())
            deadline = time.monotonic() + 3
            while _alive(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            assert not _alive(pid), f"the process {pid} started by a script stopped at its timeout is still running"
        finally:
            if pid and _alive(pid):
                os.kill(pid, signal.SIGKILL)


def run_invariants(subject: SkillShellSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class SkillShellConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> SkillShellSubject:
        return SkillShellSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
