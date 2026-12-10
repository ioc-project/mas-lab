#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The timer kit is mutation-tested: each deliberately broken plugin must turn its named invariant red, and the
registered timer plugin must pass, over a simulated inbox and over the real one with its clock set by hand."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace

import pytest
from mas.runtime.registry import get_registry
from mas.runtime.system_plugins.contract import SystemPluginBase, ToolDefinition, UnknownSystemToolError
from mas.testkit.certify import known_findings
from mas.testkit.contracts.timer import INVARIANTS, SimulatedInbox, TimerConformance, TimerSubject, run_invariants


class Timer(SystemPluginBase):
    """A correct plugin: two tools over the inbox of the agent; it keeps no timer of its own."""

    name = "timer"

    def __init__(self, **settings):
        self.max_timers = settings.get("max_timers")
        self.max_after_s = settings.get("max_after_s")

    def tools(self, ctx=None):
        return (
            ToolDefinition(name="timer_set", description="arm", parameters={"type": "object"}),
            ToolDefinition(name="timer_cancel", description="cancel", parameters={"type": "object"}),
        )

    def bind(self, session):
        self.bound = SimpleNamespace(agent=session.agent_id, session=session.session_id)
        return self.bound

    def restore(self, snapshot):  # the due times are in the inbox's checkpoint
        return self.bound

    def call(self, tool, args, *, state, context):
        host = context.ctx.agent_comm.inbox(state.agent)
        if host is None:
            return "[timer] this agent has no inbox, so it cannot receive a timer"
        ident = args.get("id")
        if tool not in ("timer_set", "timer_cancel"):
            raise UnknownSystemToolError(tool)
        if not isinstance(ident, str) or not ident or isinstance(ident, bool) or set(args) - {"id", "after_s"}:
            return "[timer] bad id"
        if tool == "timer_cancel":
            return "cancelled" if self.cancel(host, state, ident) else "no such timer"
        after = args.get("after_s")
        if isinstance(after, bool) or not isinstance(after, (int, float)) or not math.isfinite(after) or after < 0:
            return "[timer] bad delay"
        if self.over_limit(host, state, ident, after):
            return "[timer] over the limit"
        if self.arm(host, state, ident, after) is False:
            return "[timer] this agent's inbox starts no turn on a message, so it cannot receive a timer"
        return "armed"

    def over_limit(self, host, state, ident, after):
        if self.max_after_s is not None and after > self.max_after_s:
            return True
        armed = host.timers_of(state.agent, state.session)
        return self.max_timers is not None and ident not in armed and len(armed) >= self.max_timers

    def arm_plain(self, host, state, ident, after):
        return host.set_timer(state.agent, state.session, ident, after)

    def arm(self, host, state, ident, after):
        return host.set_timer(state.agent, state.session, ident, after)

    def cancel(self, host, state, ident):
        return host.cancel_timer(state.agent, state.session, ident)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(TimerSubject(cls, "timer"), [inv_id])
    return row[2]


class SuffixesIds(Timer):
    """Arming an id again keeps the first timer: each arm gets a name of its own."""

    n = 0

    def arm(self, host, state, ident, after):
        SuffixesIds.n += 1
        host.set_timer(state.agent, state.session, ident if SuffixesIds.n % 2 else f"{ident} ", after)


class UpperCases(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, state.session, ident.upper(), after)


class ForOtherAgent(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer("someone-else", state.session, ident, after)


class Early(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, state.session, ident, after / 2)


class ArmsTwice(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, state.session, ident, after)
        host.set_timer(state.agent, state.session, ident + "​", after)


class CancelForgets(Timer):
    def cancel(self, host, state, ident):
        return True


class NoRearm(Timer):
    """Remembers what it cancelled and ignores a later arm of the same id."""

    def __init__(self):
        self.dead = set()

    def cancel(self, host, state, ident):
        self.dead.add(ident)
        return super().cancel(host, state, ident)

    def arm(self, host, state, ident, after):
        if ident not in self.dead:
            super().arm(host, state, ident, after)


class CancelUnknownRaises(Timer):
    def cancel(self, host, state, ident):
        if not super().cancel(host, state, ident):
            raise KeyError(ident)
        return True


class CancelUnknownCancelsAll(Timer):
    def cancel(self, host, state, ident):
        if super().cancel(host, state, ident):
            return True
        for other in list(host.timers_of(state.agent, state.session)):
            host.cancel_timer(state.agent, state.session, other)
        return False


class OneTimerAtATime(Timer):
    def arm(self, host, state, ident, after):
        for other in list(host.timers_of(state.agent, state.session)):
            host.cancel_timer(state.agent, state.session, other)
        super().arm(host, state, ident, after)


class ClearsOnFirstCall(Timer):
    """A plugin made afresh (after a restore) cancels every timer on its first call, to start clean."""

    swept = True

    def call(self, tool, args, *, state, context):
        if not self.swept:
            self.swept = True
            host = context.ctx.agent_comm.inbox(state.agent)
            for other in list(host.timers_of(state.agent, state.session)):
                host.cancel_timer(state.agent, state.session, other)
        return super().call(tool, args, state=state, context=context)

    def restore(self, snapshot):
        self.swept = False
        return super().restore(snapshot)


class SharesSessions(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, "", ident, after)

    def cancel(self, host, state, ident):
        return host.cancel_timer(state.agent, "", ident)


class ArmsAnything(Timer):
    """Takes any delay, a negative one as now and a bad one as five seconds."""

    def call(self, tool, args, *, state, context):
        if tool == "timer_set":
            after = args.get("after_s")
            ok = isinstance(after, (int, float)) and not isinstance(after, bool) and math.isfinite(after)
            args = {**args, "after_s": max(0, after) if ok else 5}
        ident = args.get("id")
        if tool == "timer_set" and not (isinstance(ident, str) and ident):
            args = {**args, "id": str(ident) or "empty"}
        return super().call(tool, args, state=state, context=context)

    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, state.session, ident, after)


class ReadsTheClock(Timer):
    def arm(self, host, state, ident, after):
        host.set_timer(state.agent, state.session, ident, after + time.time() % 7)


class IgnoresMaxTimers(Timer):
    def over_limit(self, host, state, ident, after):
        return self.max_after_s is not None and after > self.max_after_s


class IgnoresMaxAfter(Timer):
    def over_limit(self, host, state, ident, after):
        armed = host.timers_of(state.agent, state.session)
        return self.max_timers is not None and ident not in armed and len(armed) >= self.max_timers


class CountsAReplace(Timer):
    """Arming an id that is armed counts as a new timer, so a replace at the limit is refused."""

    def over_limit(self, host, state, ident, after):
        armed = host.timers_of(state.agent, state.session)
        return super().over_limit(host, state, ident, after) or (
            self.max_timers is not None and len(armed) >= self.max_timers
        )


class NeverFreesASlot(Timer):
    """Counts the timers it ever armed, not the ones that are armed."""

    def __init__(self, **settings):
        super().__init__(**settings)
        self.ever = set()

    def over_limit(self, host, state, ident, after):
        if self.max_after_s is not None and after > self.max_after_s:
            return True
        if self.max_timers is not None and ident not in self.ever and len(self.ever) >= self.max_timers:
            return True
        self.ever.add(ident)
        return False


class SaysArmedWithoutAWakingInbox(Timer):
    """Does not read what the inbox answered to the arm."""

    def call(self, tool, args, *, state, context):
        got = super().call(tool, args, state=state, context=context)
        return "armed" if tool == "timer_set" and got.startswith("[timer] this agent's inbox") else got


class CrashesWithoutAnInbox(Timer):
    def call(self, tool, args, *, state, context):
        if context.ctx.agent_comm.inbox(state.agent) is None:
            raise AttributeError("'NoneType' object has no attribute 'set_timer'")
        return super().call(tool, args, state=state, context=context)


class KeepsItsOwnTimer(Timer):
    """Arms a timer of its own in a thread, so the inbox does not know one is pending."""

    def arm(self, host, state, ident, after):
        import threading

        def due():
            host._runs[(state.agent, state.session)](ident)

        thread = threading.Timer(after, due)
        thread.daemon = True
        thread.start()
        return True


class BypassesTheQueue(Timer):
    """Arms the inbox's timer, far away, and runs the turn itself when the time comes."""

    def arm(self, host, state, ident, after):
        import threading

        thread = threading.Timer(after, lambda: host._runs[(state.agent, state.session)](ident))
        thread.daemon = True
        thread.start()
        return host.set_timer(state.agent, state.session, ident, 3600)


class CancelsFromItsOwnRecord(Timer):
    """Tells a cancel from its own record of what it armed, not from the inbox's answer: a timer that is firing is
    still said to be cancelled."""

    def arm(self, host, state, ident, after):
        self.__dict__.setdefault("mine", set()).add(ident)
        return super().arm(host, state, ident, after)

    def cancel(self, host, state, ident):
        super().cancel(host, state, ident)
        mine = self.__dict__.setdefault("mine", set())
        known = ident in mine
        mine.discard(ident)
        return known


MUTANTS = [
    (CancelsFromItsOwnRecord, "TM-15"),
    (KeepsItsOwnTimer, "TM-13"),
    (BypassesTheQueue, "TM-14"),
    (SuffixesIds, "TM-01"),
    (UpperCases, "TM-02"),
    (ForOtherAgent, "TM-02"),
    (Early, "TM-03"),
    (ArmsTwice, "TM-03"),
    (CancelForgets, "TM-04"),
    (NoRearm, "TM-04"),
    (CancelUnknownRaises, "TM-05"),
    (CancelUnknownCancelsAll, "TM-05"),
    (OneTimerAtATime, "TM-06"),
    (ClearsOnFirstCall, "TM-07"),
    (SharesSessions, "TM-08"),
    (ArmsAnything, "TM-09"),
    (ReadsTheClock, "TM-10"),
    (IgnoresMaxTimers, "TM-11"),
    (IgnoresMaxAfter, "TM-11"),
    (CountsAReplace, "TM-11"),
    (NeverFreesASlot, "TM-11"),
    (SaysArmedWithoutAWakingInbox, "TM-12"),
    (CrashesWithoutAnInbox, "TM-12"),
]


# What the receive host does that breaks an invariant for every plugin over it, until it is fixed (known_findings.d).
HOST_FINDINGS = {i for k, _p, i in known_findings() if k == "timer"}


def test_timer_is_correct() -> None:
    assert {i: verdict(Timer, i) for i in INVARIANTS if i not in HOST_FINDINGS} == {
        i: "ok" for i in INVARIANTS if i not in HOST_FINDINGS
    }


@pytest.mark.parametrize("inv_id", sorted(HOST_FINDINGS) or ["TM-15"])
def test_timer_is_correct_over_the_host_once_it_is_fixed(inv_id: str) -> None:
    got = verdict(Timer, inv_id)
    if got != "ok" and inv_id in HOST_FINDINGS:
        pytest.xfail("the receive host breaks it until the host fix")
    assert got == "ok"


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestTimerConformance(TimerConformance):
    plugin_class = Timer

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        try:
            super().test_invariant(inv_id)
        except AssertionError:
            if inv_id in HOST_FINDINGS:
                pytest.xfail("the receive host breaks it until the host fix")
            raise


class RealInbox:
    """The real inbox host with its clock in our hand: ``advance`` moves the clock and runs, in due order, the timers
    now due; what the host would queue for the agent is recorded instead."""

    def __init__(self, now: float = 1_000.0, snap: dict | None = None) -> None:
        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.receive_api.inbox import Inbox
        from mas.runtime.state.registry import StateRegistry

        self.now = now
        self._sent: list[tuple[str, str, str, str]] = []
        self.host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), clock=lambda: self.now)
        self.host.put = lambda env: self._sent.append((env.session, env.sender, env.recipient, env.body))
        self.registry = StateRegistry()
        self.host.declare_state(self.registry, agent_id="a")
        if snap is not None:
            self.registry.restore(snap, in_process=False)
        self.ctx = SimpleNamespace(agent_comm=SimpleNamespace(inbox=lambda _agent: self.host))

    def advance(self, seconds: float) -> None:
        self.now += seconds
        with self.host._lock:
            due = sorted(((k, v) for k, v in self.host._timers.items() if v[0] <= self.now), key=lambda kv: kv[1][0])
        for key, (_at, token) in due:
            self.host._fire_timer(key, token)

    def delivered(self) -> list[tuple[str, str, str, str]]:
        return list(self._sent)

    def timers_of(self, agent: str, session: str) -> dict[str, float]:
        return self.host.timers_of(agent, session)

    def checkpoint(self) -> dict:
        return self.registry.snapshot()

    def restored(self, snap: dict) -> RealInbox:
        return RealInbox(self.now, snap)

    def close(self) -> None:
        self.host.close()


def _timer_class():
    return get_registry().resolve_by_type("system_plugin", "timer").load_class()


@pytest.mark.parametrize("world", [SimulatedInbox, RealInbox], ids=["simulated-inbox", "real-inbox"])
def test_registered_timer_plugin_holds(world) -> None:
    rows = run_invariants(TimerSubject(_timer_class(), "timer", world))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok" and i not in HOST_FINDINGS] == []
