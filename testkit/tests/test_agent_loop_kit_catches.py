#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_loop kit is mutation-tested: each broken loop turns its named invariant red; registered ones pass."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from kit_rows import one_row
from mas.runtime.contracts.agent_loop import LoopError, LoopReply, LoopTask
from mas.runtime.registry import get_registry
from mas.testkit.contracts.agent_loop import (
    ENV_VARIANTS,
    INVARIANTS,
    VARIANTS,
    AgentLoopConformance,
    AgentLoopSubject,
    run_invariants,
)


class Good:
    loop_id = "good-loop"

    def __init__(self, fail: bool = False, mode: str = "") -> None:
        self.fail = fail
        self.mode = mode

    def _hostile(self, task: LoopTask) -> LoopReply:
        """A harness that hangs, floods or is given too much: the loop's caps end the task."""
        if self.mode == "hang":
            time.sleep(0.3)
        raise LoopError(f"the {self.mode} cap was reached")

    def run(self, task: LoopTask) -> LoopReply:
        if self.mode:
            return self._hostile(task)
        if self.fail:
            raise LoopError("the harness failed")
        return LoopReply(text=task.text, context_id=task.context_id)

    def close(self) -> None:
        return None


class BadId(Good):
    loop_id = "Good_Loop"


class BadShape(Good):
    def run(self, task):
        return LoopReply(text=task.text, context_id=task.context_id, artifacts=[{"a": 1}])  # a list, not a tuple


class Truncates(Good):
    def run(self, task):
        return LoopReply(text=task.text[:1000].replace("\n", " "), context_id=task.context_id)


class NewConversation(Good):
    def run(self, task):
        return LoopReply(text=task.text, context_id="a-new-conversation")


class Remembers(Good):
    def __init__(self, fail: bool = False, mode: str = "") -> None:
        super().__init__(fail, mode)
        self.seen = 0

    def run(self, task):
        self.seen += 1
        return LoopReply(text=task.text + ("!" * (self.seen - 1)), context_id=task.context_id)


class Mixes(Good):
    last = ""

    def run(self, task):
        self.last = task.text
        time.sleep(0.02)
        return LoopReply(text=self.last, context_id=task.context_id)


class WrongError(Good):
    def run(self, task):
        if self.fail:
            raise RuntimeError("the harness failed")
        return super().run(task)


class LeakyError(Good):
    def run(self, task):
        if self.fail:
            raise LoopError(f"the harness failed for {task.caller} with {dict(task.headers)}")
        return super().run(task)


class CloseTwice(Good):
    closed = False

    def close(self) -> None:
        if self.closed:
            raise RuntimeError("already closed")
        self.closed = True


SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]
SPAWNED: list[subprocess.Popen] = []


class Spawns(Good):
    """Starts a process for each task and ends every one of them in close."""

    def run(self, task):
        SPAWNED.append(subprocess.Popen(SLEEPER))  # noqa: S603
        return super().run(task)

    def close(self) -> None:
        for proc in SPAWNED:
            proc.kill()
            proc.wait()


class LeavesProcess(Spawns):
    def close(self) -> None:
        return None


class LeavesProcessOnFailure(Spawns):
    def run(self, task):
        if self.fail:
            SPAWNED.append(subprocess.Popen(SLEEPER))  # noqa: S603 - a failed task forgets its harness
            raise LoopError("the harness failed")
        return super().run(task)

    def close(self) -> None:
        for proc in SPAWNED[:-3] if self.fail else SPAWNED:
            proc.kill()
            proc.wait()


class EnvEcho(Good):
    """Starts a harness with the environment it is given and answers with the one the harness saw."""

    inherit = False

    def __init__(self, fail: bool = False, env: dict | None = None, mode: str = "") -> None:
        super().__init__(fail, mode)
        self.env = dict(env or {})

    def run(self, task):
        env = {**os.environ, **self.env} if self.inherit else self.env
        code = "import json, os; print(json.dumps(dict(os.environ)))"
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)  # noqa: S603
        return LoopReply(text=out.stdout.strip(), context_id=task.context_id)


class InheritsEnv(EnvEcho):
    inherit = True


class HangsForever(Good):
    """Its harness never answers and nothing ends the wait for a while."""

    def _hostile(self, task):
        if self.mode == "hang":
            time.sleep(3.5)
        return super()._hostile(task)


class FloodAnswered(Good):
    """No cap on what the harness writes: the flood is taken for the reply."""

    def _hostile(self, task):
        if self.mode == "flood":
            return LoopReply(text="y" * 10_000, context_id=task.context_id)
        return super()._hostile(task)


class OversizeTaskTaken(Good):
    def _hostile(self, task):
        if self.mode == "oversize":
            return LoopReply(text=task.text, context_id=task.context_id)
        return super()._hostile(task)


class CapRaisesOther(Good):
    def _hostile(self, task):
        if self.mode == "flood":
            raise MemoryError("flooded")
        return super()._hostile(task)


class HangLeavesProcess(Good):
    def _hostile(self, task):
        if self.mode == "hang":
            SPAWNED.append(subprocess.Popen(SLEEPER))  # noqa: S603 - the hung harness is never stopped
        return super()._hostile(task)


BOUND_MUTANTS = (HangsForever, FloodAnswered, OversizeTaskTaken, CapRaisesOther, HangLeavesProcess)


def verdict(cls: type, inv_id: str) -> str:
    failing = (
        (lambda: cls(fail=True))
        if cls in (WrongError, LeakyError, LeavesProcessOnFailure)
        else (lambda: Good(fail=True))
    )
    env_cls = cls if issubclass(cls, EnvEcho) else EnvEcho
    subject = AgentLoopSubject(
        cls,
        "good-loop",
        failing,
        lambda env: env_cls(env=env),
        lambda mode: ((cls if cls in BOUND_MUTANTS else Good)(mode=mode), 0.3),
        starts_process=True,
    )
    try:
        row = one_row(run_invariants(subject, [inv_id]))
    finally:
        for proc in SPAWNED:
            proc.kill()
            proc.wait()
        SPAWNED.clear()
    return row[2]


MUTANTS = [
    (BadId, "AL-01"),
    (BadShape, "AL-02"),
    (Truncates, "AL-03"),
    (NewConversation, "AL-04"),
    (Remembers, "AL-05"),
    (Mixes, "AL-06"),
    (WrongError, "AL-07"),
    (LeakyError, "AL-08"),
    (CloseTwice, "AL-09"),
    (LeavesProcess, "AL-10"),
    (LeavesProcessOnFailure, "AL-10"),
    (InheritsEnv, "AL-11"),
    (HangsForever, "AL-12"),
    (FloodAnswered, "AL-12"),
    (OversizeTaskTaken, "AL-12"),
    (CapRaisesOther, "AL-12"),
    (HangLeavesProcess, "AL-12"),
]
# a loop that remembers also alters the text and mixes concurrent tasks
# and a loop that starts its processes itself, not through the host's door, is also caught by AL-14
COLLATERAL = {
    "Remembers": {"AL-03", "AL-06"},
    "InheritsEnv": {"AL-03", "AL-06", "AL-14"},
    "LeavesProcess": {"AL-14"},
    "LeavesProcessOnFailure": {"AL-14"},
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_a_loop_that_starts_and_ends_its_processes_holds() -> None:
    assert verdict(Spawns, "AL-10") == "ok"


def test_every_invariant_has_a_mutant() -> None:
    # AL-14 is about the host's process door: its mutants are in test_api_gate_host_doors_catches
    assert {i for _, i in MUTANTS} | {"AL-13", "AL-14"} == set(INVARIANTS)


def _subject_with_host(monkeypatch: pytest.MonkeyPatch | None = None) -> AgentLoopSubject:
    binding = {"type": "stdio-harness", "params": {"command": ["/bin/cat"], "allow": ["/bin/cat"]}}
    return AgentLoopSubject(Good, "stdio-harness", None, None, None, binding)


def test_the_governed_wrapper_is_checked_with_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_invariants(_subject_with_host(), ["AL-13"])[0][2] == "ok"


def test_a_wrapper_that_lets_a_blocked_task_through_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.standard.plugins.loop.governed import GovernedLoop

    monkeypatch.setattr(GovernedLoop, "run", lambda self, task: self._inner.run(task))
    assert run_invariants(_subject_with_host(), ["AL-13"])[0][2] == "fail"


def test_a_host_that_does_not_wrap_the_loop_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    import mas.ctl.session.loop as host_module

    real = host_module.LoopHost
    monkeypatch.setattr(host_module, "LoopHost", lambda loop, shell: real(loop=loop._inner, shell=shell))
    assert run_invariants(_subject_with_host(), ["AL-13"])[0][2] == "fail"


def test_a_wrapper_that_refuses_what_governance_allows_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.standard.plugins.loop.governed import GovernedLoop
    from mas.runtime.contracts.agent_loop import LoopDenied

    def deny(self, task):
        raise LoopDenied("BLOCK", "x", "always")

    monkeypatch.setattr(GovernedLoop, "run", deny)
    assert run_invariants(_subject_with_host(), ["AL-13"])[0][2] == "fail"


class TestGoodConformance(AgentLoopConformance):
    plugin_name = "good-loop"

    def make_plugin(self):
        return Good()

    def make_failing(self):
        return Good(fail=True)

    def make_env(self, env):
        return EnvEcho(env=env)

    def make_hostile(self, mode):
        return Good(mode=mode), 0.3


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "agent_loop")


def test_every_registered_loop_has_a_variant() -> None:
    assert {v(Path("."))[0] for v in VARIANTS.values()} == set(_registered())


def test_the_posix_tools_the_stdio_variants_run_exist() -> None:
    assert Path("/bin/cat").exists() and Path("/usr/bin/false").exists()


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_registered_loop_holds(variant: str, tmp_path: Path) -> None:
    name, make, failing = VARIANTS[variant](tmp_path)
    make_env = ENV_VARIANTS[variant](tmp_path) if variant in ENV_VARIANTS else None
    from mas.testkit.contracts import agent_loop as kit

    hostile = binding = None
    if name == "stdio-harness":
        _, framing, lifecycle = variant.split("/")
        hostile = kit._stdio_hostile(lifecycle, framing, tmp_path)
        binding = {"type": name, "params": {"command": ["/bin/cat"], "allow": ["/bin/cat"]}}
    elif name == "a2a-harness":
        hostile = kit._a2a_hostile
        binding = {"type": name, "params": {"url": "http://127.0.0.1:9"}}
    rows = run_invariants(
        AgentLoopSubject(
            make,
            name,
            failing,
            make_env,
            hostile,
            binding,
            kit._starts(get_registry().resolve_by_type("agent_loop", name).load_class()),
        )
    )
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
    # every harness that is a process is asked about its environment, and it holds; a2a has none: no row
    assert {i: v for i, _, v, _ in rows}.get("AL-11") == ("ok" if name == "stdio-harness" else None)


def test_a_harness_that_declares_it_starts_no_process_is_not_asked_about_its_environment(tmp_path: Path) -> None:
    for declared in (False, None):  # it declares no process, or declares nothing: no environment to hold it to
        rows = run_invariants(AgentLoopSubject(lambda: Good(), "good-loop", starts_process=declared), ["AL-11"])
        assert one_row(rows)[2] == "outside"
    # a loop that declares a process and gives the kit no way to see its environment fails, saying what to give
    rows = run_invariants(AgentLoopSubject(lambda: Good(), "good-loop", starts_process=True), ["AL-11"])
    assert rows[0][2] == "fail" and "make_env" in rows[0][3]


@pytest.mark.parametrize(
    ("inv_id", "hook"), [("AL-07", "make_failing"), ("AL-08", "make_failing"), ("AL-12", "make_hostile")]
)
def test_a_subject_without_the_hook_an_invariant_needs_fails_and_says_which(inv_id: str, hook: str) -> None:
    rows = run_invariants(AgentLoopSubject(lambda: Good(), "good-loop"), [inv_id])
    assert rows[0][2] == "fail" and hook in rows[0][3]


def test_the_registered_loops_declare_whether_they_start_a_process() -> None:
    from library_ioa.plugins.a2a.harness import A2AHarnessLoop
    from mas.library.standard.plugins.loop.stdio_harness import StdioHarnessLoop
    from mas.runtime.contracts.apis import declared_uses

    assert "process.start" in declared_uses(StdioHarnessLoop, "agent_loop")
    assert "process.start" not in declared_uses(A2AHarnessLoop, "agent_loop")
