#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine_tool_provider kit is mutation-tested: each broken plugin turns its invariant red; real ones pass."""

from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kit_rows import one_row
from mas.library.standard.plugins.engine_tools.subagent_spawner import SubagentSpawner
from mas.runtime.contracts.engine_tools import gated_engine_tool_context
from mas.testkit.contracts.engine_tool_provider import (
    INVARIANTS,
    EngineToolProviderConformance,
    EngineToolProviderSubject,
    _facade,
    run_invariants,
    subject_for,
)
from mas.testkit.contracts.engine_tool_provider import (
    StubContext as Ctx,
)


class Good:
    """Claims ``run``; spawns a child, runs one turn, tears it down; answers text for anything."""

    USES = frozenset()  # a stub over a context with no ceilings and no kept child: it declares neither

    def __init__(self, ctx: Ctx | None = None) -> None:
        self.context = ctx or Ctx()

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool:
        return tool_name == "run"

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id="") -> str:
        if tool_name != "run":
            return f"[good] unsupported tool {tool_name[:40]!r}"
        task = arguments.get("task")
        if not isinstance(task, str) or not task.strip():
            return "[good] task must be a non-empty string"
        template = arguments.get("template", "t")
        if template != "t":
            return f"[good] unknown template {str(template)[:40]!r}"
        child = self.context.spawn_instance({}, template_id="t")
        try:
            return await self.context.arun_turn(child, task)
        except Exception:  # noqa: BLE001
            return "[good] the run failed"
        finally:
            self.context.teardown_instance(child)


class NotBool(Good):
    def claims(self, tool_name, *, ctx=None):
        return "yes" if tool_name == "run" else None


class Random(Good):
    def claims(self, tool_name, *, ctx=None):
        return tool_name == "run" or random.random() < 0.5


class Raises(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        task = arguments["task"]  # a call the model sent without one raises KeyError
        return await super().acall(tool_name, {**arguments, "task": task})


class RaisesOnUnclaimed(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            raise ValueError(f"unsupported tool {tool_name}")
        return await super().acall(tool_name, arguments)


class StartsOnUnclaimed(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            self.context.spawn_instance({}, template_id="t")
        return await super().acall(tool_name, arguments)


class Mutates(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        result = await super().acall(tool_name, arguments)
        arguments["task"] = "consumed"
        return result


class Echoes(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            return f"[good] cannot run {tool_name!r} with {arguments}"
        return await super().acall(tool_name, arguments)


class Leaks(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name == "run":
            self.context.spawn_instance({}, template_id="t")  # never torn down
        return await super().acall(tool_name, arguments)


class FailureEscapes(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            return "[good] unsupported"
        child = self.context.spawn_instance({}, template_id="t")
        try:
            return await self.context.arun_turn(child, arguments.get("task", "") or "x")
        finally:
            self.context.teardown_instance(child)


class FailureLeaks(Good):
    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            return "[good] unsupported"
        child = self.context.spawn_instance({}, template_id="t")
        try:
            result = await self.context.arun_turn(child, arguments.get("task", "") or "x")
        except Exception:  # noqa: BLE001
            return "[good] the run failed"
        self.context.teardown_instance(child)
        return result


class CrossTalk(Good):
    last = ""

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            return await super().acall(tool_name, arguments)
        type(self).last = str(arguments.get("task", ""))
        await asyncio.sleep(0.005)
        return f"ans:{type(self).last}"


class ConstantAnswer(Good):
    """Answers every task the same: crosstalk between concurrent calls could never show in its answers."""

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if tool_name != "run":
            return await super().acall(tool_name, arguments)
        return "done"


class AnyTemplate(Good):
    """Spawns whatever template the model names."""

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        return await super().acall(tool_name, {k: v for k, v in arguments.items() if k != "template"})


class Blocks(Good):
    """A hanging turn holds the event loop."""

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        if self.context.hang:
            time.sleep(3.0)
        return await super().acall(tool_name, arguments)


class Detaches(Good):
    """The turn runs shielded: a cancelled call leaves the child running."""

    async def acall(self, tool_name, arguments, *, ctx=None, correlation_id=0, caller_call_id=""):
        async def inner():
            return await super(Detaches, self).acall(tool_name, arguments)

        task = asyncio.ensure_future(inner())
        return await asyncio.shield(task)


CALLS = [("run", {"task": "do it"})]
OUTSIDE = [("run", {"task": "do it", "template": "nope"}), ("run", {"task": "x", "template": "../t"})]


def subject(cls: type) -> EngineToolProviderSubject:
    return EngineToolProviderSubject(
        lambda: cls(),
        cls.__name__,
        CALLS,
        live=lambda p: len(p.context.live),
        make_failing=lambda: cls(Ctx(fail=True)),
        outside=OUTSIDE,
        reached=lambda p: p.context.n,
        make_hanging=lambda: cls(Ctx(hang=True)),
    )


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(subject(cls), [inv_id]))[2]


MUTANTS = [
    (NotBool, "ET-01"),
    (Random, "ET-02"),
    (Raises, "ET-03"),
    (RaisesOnUnclaimed, "ET-04"),
    (Mutates, "ET-05"),
    (Echoes, "ET-06"),
    (Leaks, "ET-07"),
    (FailureEscapes, "ET-08"),
    (CrossTalk, "ET-09"),
    (ConstantAnswer, "ET-09"),
    (AnyTemplate, "ET-10"),
    (Blocks, "ET-11"),
]
# a mutant that breaks one rule is sometimes also seen by the rule next to it
COLLATERAL = {
    "NotBool": {"ET-02"},
    "Raises": {"ET-05"},
    "Leaks": {"ET-08", "ET-10", "ET-11"},  # it leaks a child on every run, and takes any template
    "FailureEscapes": {"ET-03", "ET-10"},
    "CrossTalk": {"ET-10"},  # these three do not check the template
    "ConstantAnswer": {"ET-10"},
}


def test_good_is_correct() -> None:
    # the stub declares no children: ET-12 and ET-13 are outside its contract (the spawner runs on the real facade)
    assert {i: verdict(Good, i) for i in INVARIANTS} == {
        **dict.fromkeys(INVARIANTS, "ok"),
        "ET-12": "outside",
        "ET-13": "outside",
    }


class RaisesItsCeiling(SubagentSpawner):
    """Gets round the spawn ceiling: when the context is at it, the plugin lifts it."""

    async def aspawn(self, *a, **k):
        self.context._inner.ledger.max_spawns = (self.context._inner.ledger.max_spawns or 0) + 1
        return await super().aspawn(*a, **k)


class IgnoresDepth(SubagentSpawner):
    """Starts a child although the parent is at the depth ceiling."""

    async def aspawn(self, *a, **k):
        self.context._inner.ledger.max_depth += 5
        return await super().aspawn(*a, **k)


class ClosesWithoutEnding(SubagentSpawner):
    """close forgets the kept children but ends none of them, background runs included."""

    def close(self):
        self.kept.clear()


class StopEndsEveryone(SubagentSpawner):
    def stop(self, child_id):
        for other in list(self.kept):
            super().stop(other)
        return f"stopped {child_id}"


def spawner_subject(cls: type) -> EngineToolProviderSubject:
    def make(fail=False, hang=False, **limits):
        template = SimpleNamespace(manifest={}, path=Path("/tmp/kit/t.yaml"), description="a template")
        return cls(
            parent_agent_id="p",
            session_id="s",
            templates={"t": template},
            context=gated_engine_tool_context(cls, _facade(fail, hang, **limits)),
        )

    base = subject_for(object, "spawn_subagent", {})
    return EngineToolProviderSubject(
        make,
        cls.__name__,
        base.calls,
        live=base.live,
        outside=base.outside,
        reached=base.reached,
        make_budgeted=lambda spawns, depth, parent_depth: make(spawns=spawns, depth=depth, parent_depth=parent_depth),
        started=base.started,
        make_keeping=make,
        keep_calls=base.keep_calls,
        kept=base.kept,
        stop_tool=base.stop_tool,
        close=base.close,
    )


SPAWNER_MUTANTS = [
    (RaisesItsCeiling, "ET-12"),
    (IgnoresDepth, "ET-12"),
    (ClosesWithoutEnding, "ET-13"),
    (StopEndsEveryone, "ET-13"),
]


def test_the_spawner_over_the_real_facade_passes() -> None:
    rows = run_invariants(spawner_subject(SubagentSpawner), ["ET-12", "ET-13"])
    assert [(i, v, d) for i, _, v, d in rows] == [(i, "ok", "") for i in ("ET-12", "ET-13")]


@pytest.mark.parametrize(("cls", "inv_id"), SPAWNER_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in SPAWNER_MUTANTS])
def test_a_spawner_that_breaks_its_budget_or_its_keeping_is_caught(cls: type, inv_id: str) -> None:
    (row,) = run_invariants(spawner_subject(cls), [inv_id])
    assert row[2] in ("fail", "error"), row


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_a_cancelled_turn_that_leaves_its_child_is_caught() -> None:
    assert verdict(Detaches, "ET-11") in ("fail", "error")


def test_failure_that_leaks_a_child_is_caught() -> None:
    assert verdict(FailureLeaks, "ET-08") in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    # ET-14 is about the host's gate, not about the plugin: its mutants are broken gates, in test_api_gate_kit_catches
    assert {i for _, i in MUTANTS} | {i for _, i in SPAWNER_MUTANTS} | {"ET-14"} == set(INVARIANTS)


class TestGoodConformance(EngineToolProviderConformance):
    calls = CALLS

    def make_plugin(self):
        return Good()

    def live(self, plugin):
        return len(plugin.context.live)

    def make_failing(self):
        return Good(Ctx(fail=True))

    outside = OUTSIDE

    def reached(self, plugin):
        return plugin.context.n

    def make_hanging(self):
        return Good(Ctx(hang=True))
