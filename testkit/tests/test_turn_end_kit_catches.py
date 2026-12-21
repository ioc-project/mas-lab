#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The turn_end kit is mutation-tested: each broken plugin turns its named invariant red; registered ones pass."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.library.standard.plugins.turn_end.default import DefaultCall
from mas.runtime.contracts.send_api import AddressView
from mas.runtime.contracts.turn_end import EndCall, Stop, TurnEndError
from mas.runtime.registry import get_registry
from mas.testkit.contracts.turn_end import INVARIANTS, TurnEndConformance, TurnEndSubject, run_invariants


class Good(DefaultCall):
    """The default plugin."""


class NoName(Good):
    def end(self, ctx):
        return EndCall("", {}) if ctx.outcome == "error" else super().end(ctx)


class Once(Good):
    """Answers the call the first time only."""

    n = 0

    def end(self, ctx):
        type(self).n += 1
        return EndCall("reply", {}) if self.n == 1 else None


class BadStop(Good):
    def stop(self, done, elapsed_s):
        return "round_limit" if super().stop(done, elapsed_s) else None


class Lifts(Good):
    """Stops at exactly the bound and not after."""

    def stop(self, done, elapsed_s):
        if self.max_turns is not None:
            return Stop("round_limit") if done == self.max_turns else None
        return super().stop(done, elapsed_s)


class StopsAtStart(Good):
    def stop(self, done, elapsed_s):
        if (self.max_turns or self.max_s) and done == 0 and elapsed_s == 0.0:
            return Stop("round_limit")
        return super().stop(done, elapsed_s)


class OffByOne(Good):
    def stop(self, done, elapsed_s):
        if self.max_turns is not None and done > self.max_turns:
            return Stop("round_limit")
        if self.max_s is not None and elapsed_s > self.max_s:
            return Stop("deadline")
        return None


class Crashes(Good):
    def check(self, agent, reach, spec):
        reach[agent]  # a KeyError for an agent the view does not hold
        super().check(agent, reach, spec)


class Multiline(Good):
    def check(self, agent, reach, spec):
        if agent == "ghost":
            raise TurnEndError("the agent does not reach anyone\nadd a topology")


class Writes(Good):
    def check(self, agent, reach, spec):
        if isinstance(reach, dict):
            reach.setdefault("seen", AddressView())
        if isinstance(spec, dict):
            spec["checked"] = True


class Lenient(Good):
    def __init__(self, **kw):
        super().__init__()


class NotAnEnd(Good):
    """Names a send that does not end the turn."""

    def end(self, ctx):
        return EndCall("send", {"to": "b"})


class NoTool(Good):
    def end(self, ctx):
        return EndCall("frobnicate", {})


class LaxEnd(Good):
    """Takes any call it is given: check looks at none of them."""

    def check(self, agent, reach, spec):
        return None


class IgnoresRing(Good):
    def check(self, agent, reach, spec):
        from mas.library.standard.lib.comm.turn_end import check_call

        for key, call in self.calls.items():
            if call is not None:
                check_call(key, call, agent, reach, spec, True)


class RefusesBounded(Good):
    def check(self, agent, reach, spec):
        from mas.library.standard.lib.comm.turn_end import check_call

        for key, call in self.calls.items():
            if call is not None:
                check_call(key, call, agent, reach, spec, False)


class LeavesTheTurnOpen(Good):
    """Names a send that does not carry the end marker: the call goes out and the turn has no termination."""

    def end(self, ctx):
        call = super().end(ctx)
        return EndCall(call.name, {k: v for k, v in call.args.items() if k != "end"}) if call else call


class OffByOneFanOut(Good):
    """Allows one open delegation more than it was given."""

    def __init__(self, **kw):
        super().__init__(**kw)
        if self.max_delegations is not None:
            self.max_delegations += 1


class ForgetsDepth(Good):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.max_depth = None


class Bare(Good):
    """Takes no setting and declares none: it names no call, and has no bound."""

    SETTINGS = frozenset()

    def __init__(self) -> None:
        super().__init__()


class DeclaresAndTakesNone(Bare):
    """Declares every setting and takes none of them."""

    SETTINGS = Good.SETTINGS


class BoundsOnlyTurns(Good):
    """Declares max_turns and no other setting."""

    SETTINGS = frozenset({"max_turns"})

    def __init__(self, *, max_turns: int | None = None) -> None:
        super().__init__(max_turns=max_turns)


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(TurnEndSubject(cls, cls.__name__), [inv_id]))
    return row[2]


MUTANTS = [
    (NoName, "TE-01"),
    (Once, "TE-02"),
    (BadStop, "TE-03"),
    (Lifts, "TE-04"),
    (StopsAtStart, "TE-05"),
    (OffByOne, "TE-06"),
    (Crashes, "TE-07"),
    (Multiline, "TE-07"),
    (Writes, "TE-08"),
    (Lenient, "TE-09"),
    (NotAnEnd, "TE-10"),
    (NoTool, "TE-10"),
    (LaxEnd, "TE-10"),
    (IgnoresRing, "TE-11"),
    (RefusesBounded, "TE-11"),
    (NotAnEnd, "TE-12"),
    (LeavesTheTurnOpen, "TE-12"),
    (OffByOneFanOut, "TE-13"),
    (ForgetsDepth, "TE-13"),
]


@pytest.mark.parametrize("inv_id", ["TE-06", "TE-10", "TE-11", "TE-13"])
def test_a_plugin_that_declares_no_setting_is_outside_their_invariants(inv_id: str) -> None:
    assert verdict(Bare, inv_id) == "outside"


@pytest.mark.parametrize("inv_id", ["TE-06", "TE-10", "TE-11", "TE-13"])
def test_a_plugin_that_declares_a_setting_and_takes_none_fails(inv_id: str) -> None:
    assert verdict(DeclaresAndTakesNone, inv_id) in ("fail", "error")


def test_a_plugin_is_held_to_the_settings_it_declares() -> None:
    assert verdict(BoundsOnlyTurns, "TE-06") == "ok"
    assert verdict(BoundsOnlyTurns, "TE-09") == "ok"
    assert (verdict(BoundsOnlyTurns, "TE-10"), verdict(BoundsOnlyTurns, "TE-13")) == ("outside", "outside")


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(TurnEndConformance):
    plugin_class = Good


def test_good_is_checked_through_a_lambda() -> None:
    def run(cls: type, params: dict):  # the shape of certify's own closure
        return run_invariants(TurnEndSubject(lambda: cls(**params), "good"))

    assert {i: v for i, _, v, _ in run(Good, {})} == dict.fromkeys(INVARIANTS, "ok")


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "turn_end")
