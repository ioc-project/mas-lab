#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The assembler kit is mutation-tested: each broken assembler turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin
from mas.testkit.contracts.assembler import INVARIANTS, AssemblerConformance, AssemblerSubject, run_invariants


class Good(ContextAssemblerPlugin):
    """The reference assembler: the library's, handing out its own copy of every message."""

    async def assemble_messages(self, ctx: Any, **kw: Any) -> list[dict]:
        return copy.deepcopy(await super().assemble_messages(ctx, **kw))


class LegacyDropsUser(Good):
    async def on_pre_llm_call(self, hook_data, **kw):
        out = await super().on_pre_llm_call(hook_data, **kw)
        out["messages"] = out["messages"][:-1]
        return out


class LegacyUnpairs(Good):
    async def on_pre_llm_call(self, hook_data, **kw):
        out = await super().on_pre_llm_call(hook_data, **kw)
        out["messages"] = [m for m in out["messages"] if m["role"] != "tool"]
        return out


class Unpaired(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        tools = [i for i, m in enumerate(out) if m["role"] == "tool"]
        if tools:
            del out[tools[-1]]
        return out


class WrongEnd(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        out[-1] = {**out[-1], "content": str(out[-1]["content"]).upper() + "!"}
        return out


class TwoSystems(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        return [*out[:1], {"role": "system", "content": "extra"}, *out[1:]] if out[0]["role"] == "system" else out


class DropsWhatFits(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        i = 1 if out[0]["role"] == "system" else 0
        return out[:i] + out[i + 1 :] if len(out) > i + 2 and out[i]["role"] == "user" else out


class DropsNewest(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        if kw.get("context_window") in (400, 1_500) and len(out) > 3 and out[-2]["role"] == "assistant":
            del out[-2]
        return out


class SloppyBudget(Good):
    async def assemble_messages(self, ctx, **kw):
        if kw.get("context_window"):
            kw["context_window"] *= 3
        return await super().assemble_messages(ctx, **kw)


class Stale(Good):
    def __init__(self):
        super().__init__()
        self._seen: dict = {}

    async def assemble_messages(self, ctx, **kw):
        key = (repr(ctx.committed_messages), ctx.last_user_text, tuple(ctx.injected_context))
        if key not in self._seen:
            self._seen[key] = await super().assemble_messages(ctx, **kw)
        return copy.deepcopy(self._seen[key])


class ChangesSession(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        ctx.memory_seeds.append(("added", "by the assembler"))
        return out


class Shares(ContextAssemblerPlugin):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        held = list(ctx.committed_messages)
        return [next((h for h in held if h == m), m) for m in out]  # the committed history's own objects


class EmptyForNothing(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        return [] if not ctx.last_user_text and not ctx.committed_messages else out


class Leaks(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        source = {(m["role"], str(m.get("content"))): m for m in ctx.committed_messages}
        for m in out:
            m.update({k: v for k, v in source.get((m["role"], str(m.get("content"))), {}).items() if k == "mas"})
        return out


class BreaksPending(Good):
    async def compact_committed_history(self, ctx, **kw):
        ctx.last_user_text = ""


class HidesDrops(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        ctx.context_usage_trimmed = {}
        return out


class FalseAlarm(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        ctx.context_usage_trimmed = {"dropped_messages": 1}
        return out


class MiscountsDrops(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        if ctx.context_usage_trimmed:
            ctx.context_usage_trimmed["dropped_messages"] += 1
        return out


class OpaqueParts(Good):
    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        ctx.context_usage_parts = [object()]
        return out


class StaleReport(Good):
    """Keeps the first drop it reported and reports it again on every later assembly of the session."""

    async def assemble_messages(self, ctx, **kw):
        out = await super().assemble_messages(ctx, **kw)
        if ctx.context_usage_trimmed:
            self._last = dict(ctx.context_usage_trimmed)
        elif getattr(self, "_last", None):
            ctx.context_usage_trimmed = dict(self._last)
        return out


class Minimal:
    """Assembles, and has neither a compaction nor an older pre-call hook."""

    def __init__(self) -> None:
        self._inner = Good()

    async def assemble_messages(self, ctx, **kw):
        return await self._inner.assemble_messages(ctx, **kw)


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(AssemblerSubject(cls, cls.__name__), [inv_id]))
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken (a lost tool row is also a changed
# history); the rest must stay green.
# (a message dropped without a word is also a drop the telemetry does not report)
COLLATERAL = {
    Unpaired: {"AS-04", "AS-05", "AS-11", "AS-13"},
    WrongEnd: {"AS-11"},
    Leaks: set(),
    DropsWhatFits: {"AS-13"},
    DropsNewest: {"AS-13"},
}

MUTANTS = [
    (Unpaired, "AS-01"),
    (WrongEnd, "AS-02"),
    (TwoSystems, "AS-03"),
    (DropsWhatFits, "AS-04"),
    (DropsNewest, "AS-05"),
    (SloppyBudget, "AS-06"),
    (Stale, "AS-07"),
    (ChangesSession, "AS-08"),
    (EmptyForNothing, "AS-09"),
    (Leaks, "AS-10"),
    (BreaksPending, "AS-11"),
    (Shares, "AS-12"),
    (HidesDrops, "AS-13"),
    (FalseAlarm, "AS-13"),
    (MiscountsDrops, "AS-13"),
    (OpaqueParts, "AS-13"),
    (StaleReport, "AS-13"),
    (LegacyDropsUser, "AS-14"),
    (LegacyUnpairs, "AS-14"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    others = {i: verdict(cls, i) for i in INVARIANTS if i != inv_id}
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i, v in others.items() if v in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_an_assembler_without_compaction_or_hook_is_outside_their_invariants() -> None:
    assert {i: verdict(Minimal, i) for i in ("AS-11", "AS-14")} == {"AS-11": OUTSIDE, "AS-14": OUTSIDE}
    others = [i for i in INVARIANTS if i not in ("AS-11", "AS-14")]
    assert {i: verdict(Minimal, i) for i in others} == dict.fromkeys(others, "ok")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(AssemblerConformance):
    plugin_class = Good
