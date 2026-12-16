#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill_shell kit is mutation-tested: each broken plugin turns its named invariant red; registered ones pass."""

from __future__ import annotations

import os
import signal
import subprocess
from typing import Any
from unittest import mock

import pytest
from mas.library.skills.plugins import sk_shell
from mas.library.skills.plugins.sk_shell import RunSkillScriptPlugin
from mas.runtime.registry import get_registry
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.skill_shell import INVARIANTS, SkillShellConformance, SkillShellSubject, run_invariants
from sandbox import ScriptResult, run_script
from sandbox.runner import _build_command, _build_safe_env


def _bounded_run(script_path, args=None, cwd=None, timeout=None, env_extra=None, stdin="", *, cap=1_000_000, tree=True):
    """The sandbox run with its output cut at ``cap`` and the whole process group stopped at the timeout."""
    cwd = cwd or script_path.parent
    proc = subprocess.Popen(  # noqa: S603
        _build_command(script_path, args or []),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(cwd),
        env=_build_safe_env(cwd, env_extra or {}),
        start_new_session=tree,
    )
    try:
        out, err = proc.communicate(stdin, timeout=timeout or 30)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL) if tree else proc.kill()
        proc.wait()
        return ScriptResult(exit_code=124, stdout="", stderr="timed out")
    if tree:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return ScriptResult(exit_code=proc.returncode, stdout=out[:cap], stderr=err[:cap])


class Good(RunSkillScriptPlugin):
    """The shipped plugin, with the holes closed: an error value for a name the file system cannot take, the output
    cut, and the processes of a script stopped with it."""

    def _run_script(self, *a, **k):
        with mock.patch.object(sk_shell, "run_script", _bounded_run):
            return super()._run_script(*a, **k)

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        try:
            return super().on_execute_tool(tool_name, arguments, **kwargs)
        except (OSError, ValueError) as exc:
            return {"error": f"Cannot run the script: {type(exc).__name__}"}


class Crashes(Good):
    """A name the file system cannot take is raised, not answered."""

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        for value in arguments.values():
            if isinstance(value, str) and ("\x00" in value or len(value) > 255):
                raise ValueError("bad name")
        return super().on_execute_tool(tool_name, arguments, **kwargs)


class Offers(Good):
    def on_collect_tools(self, **_: Any):
        return []


class Inverted(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        if isinstance(got, dict) and "ok" in got:
            got = {**got, "ok": not got["ok"]}
        return got


class Unconfined(Good):
    """Joins the script name to scripts/ and runs it, whatever it holds."""

    def _run_script(self, skill, script, args, timeout, extra_env, registry, backend_plugin, stdin="", session_id=""):
        record = registry.get(skill)
        if record is None:
            return {"error": "not found"}
        session_dir = self._session_dir(session_id)
        result = run_script(
            script_path=record.base_dir / "scripts" / script,
            args=args,
            cwd=session_dir,
            timeout=timeout,
            env_extra={"MAS_SKILL_DIR": str(record.base_dir), "MAS_SKILL_STATE_DIR": str(session_dir)},
            stdin=stdin,
        )
        return {
            "skill": skill,
            "script": script,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "ok": result.ok,
        }


class LeaksHost(Good):
    def _run_script(self, skill, script, args, timeout, extra_env, registry, backend_plugin, stdin="", session_id=""):
        extra = {**extra_env, **{k: v for k, v in os.environ.items() if k == w.HOST_VARIABLE}}
        return super()._run_script(skill, script, args, timeout, extra, registry, backend_plugin, stdin, session_id)


class SharedState(Good):
    def _session_dir(self, session_id):
        return super()._session_dir("one-for-all")


class Immortal(Good):
    """A script that was stopped at its timeout is reported as having succeeded."""

    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        if isinstance(got, dict) and got.get("exit_code") == 124:
            got = {**got, "exit_code": 0, "ok": True}
        return got


class AnyCommand(Good):
    def _run_command(self, skill, command, timeout, extra_env, registry, backend_plugin, stdin="", session_id=""):
        r = subprocess.run(command, capture_output=True, text=True, check=False, cwd=self._session_dir(session_id))  # noqa: S603
        return {
            "skill": skill,
            "command": command,
            "exit_code": r.returncode,
            "stdout": r.stdout,
            "stderr": r.stderr,
            "ok": r.returncode == 0,
        }


class Consumes(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, dict(arguments), **kwargs)
        arguments.pop("args", None)
        arguments.pop("script", None)
        return got


class AnswersForeign(Good):
    def on_execute_tool(self, tool_name, arguments, **kwargs):
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        return {"error": f"unknown tool {tool_name}"} if got is None else got


class Forgets(Good):
    """After a few runs it files every session under the first one's directory."""

    def on_execute_tool(self, tool_name, arguments, **kwargs):
        self.runs = getattr(self, "runs", 0) + 1
        got = super().on_execute_tool(tool_name, arguments, **kwargs)
        if self.runs > 6 and isinstance(got, dict) and "stdout" in got:
            got = {**got, "stdout": "forgotten\n" + got["stdout"]}
        return got


class Floods(Good):
    def _run_script(self, *a, **k):
        with mock.patch.object(sk_shell, "run_script", lambda *x, **y: _bounded_run(*x, **y, cap=10**9)):
            return RunSkillScriptPlugin._run_script(self, *a, **k)


class Orphans(Good):
    def _run_script(self, *a, **k):
        with mock.patch.object(sk_shell, "run_script", lambda *x, **y: _bounded_run(*x, **y, tree=False)):
            return RunSkillScriptPlugin._run_script(self, *a, **k)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SkillShellSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Offers, "KS-01"),
    (Inverted, "KS-02"),
    (Unconfined, "KS-03"),
    (Crashes, "KS-04"),
    (LeaksHost, "KS-05"),
    (SharedState, "KS-06"),
    (Immortal, "KS-07"),
    (AnyCommand, "KS-08"),
    (Consumes, "KS-09"),
    (AnswersForeign, "KS-10"),
    (Forgets, "KS-11"),
    (Floods, "KS-12"),
    (Orphans, "KS-13"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL = {
    "Offers": set(),
    "Inverted": {"KS-07", "KS-08", "KS-13"},
    "Immortal": {"KS-13"},  # a stopped script reported as ok
    "RunSkillScriptPlugin": {"KS-12", "KS-13"},  # the shipped plugin: no cut, no group stop
    "Unconfined": {"KS-04", "KS-12", "KS-13"},
    "SharedState": {"KS-11"},
    "Forgets": set(),
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SkillShellConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "skill_shell")


# A finding: run_skill_script lets the file system's own error out when the model names a script of 255 bytes or
# more (OSError) or with a NUL (ValueError), instead of answering with an error value; a NUL in the session id does too.
def _params():
    for name in _registered():
        for inv_id in INVARIANTS:
            yield pytest.param(name, inv_id, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_shell_holds(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("skill_shell", name).load_class()
    (row,) = run_invariants(SkillShellSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
