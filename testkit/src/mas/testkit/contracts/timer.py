#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The timer plugin conformance kit.

A timer plugin is a system plugin that gives an agent two tools: one arms a timer (an id and a delay in seconds), one
cancels it. When a timer is due the agent's inbox puts a message from the agent to itself whose text is the timer's
id. The plugin keeps no timer of its own: the inbox keeps the due times, and its checkpoint carries them. This kit
arms and cancels through the plugin, moves time forward by hand (no wall clock, no sleeping) and reads what the
inbox delivered.

The inbox is a ``TimerWorld``: the object the plugin finds at ``ctx.agent_comm.inbox(agent_id)``, plus the means to
move time and to read what it delivered. The kit brings ``SimulatedInbox``, which keeps the rules the real inbox
keeps (one pending timer per agent, session and id; a due timer is delivered once and dropped; the checkpoint holds
absolute due times). A test may hand the kit another world, one over the real inbox, with ``world=``.

Run it from the command line, ``mas-ctl verify --plugin timer timer``, or in pytest::

    class TestMyTimer(TimerConformance):
        plugin_class = MyTimer

Hooks (all optional): ``make_plugin(**settings)`` (default ``plugin_class(**settings)``), ``world()`` (a fresh
``TimerWorld``, default ``SimulatedInbox``), ``set_tool`` and ``cancel_tool`` (the tool names, default ``timer_set`` and
``timer_cancel``). A plugin class that names ``max_timers`` and ``max_after_s`` in its ``SETTINGS`` is held to the
limits; one that does not is not.
"""

from __future__ import annotations

import asyncio
import copy
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from mas.runtime.system_plugins.apis import system_plugin_api
from mas.runtime.system_plugins.contract import CallContext, SessionContext
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()

AGENT = "agent-a"
SESSION = "s1"
IDS = ["a", "wake up", "x" * 200, "né-é", "7", "a/b", "‮"]  # what a model may name a timer


class SimulatedInbox:
    """The inbox as the timer plugin sees it, with time moved by hand.

    ``set_timer`` arms (it replaces a timer of the same agent, session and id), ``cancel_timer`` drops, ``timers_of``
    lists id -> absolute due time. ``advance`` moves the clock and delivers, in due order, every timer now due, once.
    """

    def __init__(self, now: float = 1_000.0, timers: dict | None = None) -> None:
        self.now = now
        self._timers: dict[tuple[str, str, str], float] = dict(timers or {})
        self._sent: list[tuple[str, str, str, str]] = []
        self.ctx = SimpleNamespace(agent_comm=SimpleNamespace(inbox=lambda _agent: self))

    # the host side the plugin calls
    def set_timer(self, agent_id: str, session: str, timer: str, seconds: float) -> bool:
        self._timers[(str(agent_id), str(session), str(timer))] = self.now + max(0.0, float(seconds))
        return True

    def cancel_timer(self, agent_id: str, session: str, timer: str) -> bool:
        return self._timers.pop((str(agent_id), str(session), str(timer)), None) is not None

    def timers_of(self, agent_id: str, session: str) -> dict[str, float]:
        return {k[2]: at for k, at in self._timers.items() if k[:2] == (str(agent_id), str(session))}

    # the side the kit drives
    def advance(self, seconds: float) -> None:
        self.now += seconds
        for key, _at in sorted(((k, at) for k, at in self._timers.items() if at <= self.now), key=lambda kv: kv[1]):
            del self._timers[key]
            self._sent.append((key[1], key[0], key[0], key[2]))

    def delivered(self) -> list[tuple[str, str, str, str]]:
        """``(session, sender, recipient, text)`` of every message the inbox put, in order."""
        return list(self._sent)

    def checkpoint(self) -> dict:
        return {"\t".join(k): at for k, at in self._timers.items()}

    def restored(self, snap: dict) -> SimulatedInbox:
        """A new inbox, at the same time, holding the timers of a checkpoint."""
        return SimulatedInbox(self.now, {tuple(name.split("\t")): at for name, at in snap.items()})

    def close(self) -> None:
        return None


@dataclass
class TimerSubject:
    """What the checks run on: a way to make fresh plugins and the inbox they arm timers in."""

    make: Callable[[], Any]
    name: str
    world: Callable[[], Any] = SimulatedInbox
    set_tool: str = "timer_set"
    cancel_tool: str = "timer_cancel"

    def open(self) -> Any:
        return self.world()


class _Bound:
    """A plugin bound to a session of an agent, in a world."""

    def __init__(self, s: TimerSubject, world: Any, *, session: str = SESSION, agent: str = AGENT, plugin=None):
        self.s, self.world = s, world
        self.plugin = plugin if plugin is not None else s.make()
        self.session = SessionContext(agent_id=agent, session_id=session)
        self.state = self.plugin.bind(self.session)

    def _call(self, tool: str, args: dict) -> Any:
        ctx = CallContext(ctx=self.world.ctx, apis=system_plugin_api(self.plugin, {}))
        return asyncio.run(self.plugin.acall(tool, args, state=self.state, context=ctx))

    def arm(self, ident: Any, after: Any) -> Any:
        return self._call(self.s.set_tool, {"id": ident, "after_s": after})

    def cancel(self, ident: Any) -> Any:
        return self._call(self.s.cancel_tool, {"id": ident})

    def restored_into(self, world: Any) -> _Bound:
        """The same session in a new process: a new plugin restored from this one's snapshot, over ``world``."""
        snap = copy.deepcopy(dict(self.plugin.snapshot(self.state)))
        fresh = _Bound(self.s, world, session=self.session.session_id, agent=self.session.agent_id)
        try:
            fresh.state = fresh.plugin.restore(snap)
        except NotImplementedError:
            if snap:
                raise AssertionError("it keeps state in its snapshot and cannot restore it") from None
        return fresh


def _texts(world: Any, session: str = SESSION) -> list[str]:
    return [text for sess, _sender, _to, text in world.delivered() if sess == session]


def _run(s: TimerSubject, scenario: Callable[[Any], Any]) -> Any:
    world = s.open()
    try:
        return scenario(world)
    finally:
        world.close()


@invariant("TM-01", "Arming an id that is armed replaces it: one pending timer per id, due at the new time.")
def _replaces(s: TimerSubject) -> None:
    def scenario(world: Any, ident: str) -> None:
        p = _Bound(s, world)
        p.arm(ident, 10)
        p.arm(ident, 30)
        world.advance(29.5)
        assert _texts(world) == [], f"{ident!r}: the timer that was replaced fired at its old time"
        world.advance(1)
        assert _texts(world) == [ident], f"{ident!r}: re-armed for 30 s, it gave {_texts(world)}"
        world.advance(100)
        assert _texts(world) == [ident], f"{ident!r}: fired {len(_texts(world))} times"

    for ident in IDS:
        _run(s, lambda world, ident=ident: scenario(world, ident))


@invariant("TM-02", "A due timer puts one message from the agent to itself, whose text is the timer's id.")
def _message(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        p = _Bound(s, world)
        for n, ident in enumerate(IDS):
            p.arm(ident, 5)
            world.advance(5)
            mine = world.delivered()[n:]
            assert mine == [(SESSION, AGENT, AGENT, ident)], f"{ident!r}: the message is {mine}"

    _run(s, scenario)


@invariant("TM-03", "A timer is never early and never twice: nothing before its time, one message at it, none after.")
def _timing(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        for delay in (1, 5, 59.5, 100):
            p = _Bound(s, world)
            sent = len(world.delivered())
            p.arm("t", delay)
            world.advance(delay * 0.999)
            assert len(world.delivered()) == sent, f"after_s={delay}: delivered before it was due"
            world.advance(delay * 0.001 + 0.001)
            assert len(world.delivered()) == sent + 1, (
                f"after_s={delay}: {len(world.delivered()) - sent} messages delivered when due, one expected"
            )
            world.advance(10 * delay)
            assert len(world.delivered()) == sent + 1, f"after_s={delay}: delivered again after it was due"

    _run(s, scenario)


@invariant("TM-04", "Cancel drops a timer for good, until the id is armed again; cancelling twice is harmless.")
def _cancel(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        for ident in IDS:
            p = _Bound(s, world)
            sent = len(world.delivered())
            p.arm(ident, 10)
            p.cancel(ident)
            p.cancel(ident)
            world.advance(50)
            assert len(world.delivered()) == sent, f"{ident!r}: a cancelled timer fired"
            p.arm(ident, 10)
            world.advance(9)
            assert len(world.delivered()) == sent, f"{ident!r}: armed again, it fired early"
            world.advance(2)
            assert len(world.delivered()) == sent + 1, f"{ident!r}: armed again after a cancel, it did not fire"

    _run(s, scenario)


@invariant("TM-05", "Cancelling an id that is not armed is harmless: no error, and no other timer is touched.")
def _cancel_unknown(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        p = _Bound(s, world)
        p.arm("keep", 10)
        for stranger in ("never-armed", "", "KEEP", "keep ", "kee", "k*"):
            try:
                p.cancel(stranger)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"cancelling {stranger!r}, which is not armed, raised {exc!r}") from None
        world.advance(10)
        assert _texts(world) == ["keep"], (
            f"cancelling ids that are not armed changed the timer that is: {_texts(world)}"
        )

    _run(s, scenario)


@invariant(
    "TM-06", "Several timers are independent: each fires once at its own time with its own id; cancel is per id."
)
def _several(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        p = _Bound(s, world)
        p.arm("late", 30)
        p.arm("early", 10)
        p.arm("middle", 20)
        p.arm("dropped", 15)
        p.cancel("dropped")
        world.advance(10)
        assert _texts(world) == ["early"], f"at 10 s: {_texts(world)}"
        world.advance(10)
        assert _texts(world) == ["early", "middle"], f"at 20 s: {_texts(world)}"
        world.advance(100)
        assert _texts(world) == ["early", "middle", "late"], f"at the end: {_texts(world)}"

    _run(s, scenario)


@invariant("TM-07", "Timers armed at a checkpoint fire at their remaining time, once, in a plugin restored from it.")
def _restored(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        p = _Bound(s, world)
        p.arm("a", 30)
        p.arm("b", 60)
        p.arm("c", 90)
        p.cancel("c")
        world.advance(20)
        again = p.restored_into(world.restored(world.checkpoint()))
        w2 = again.world
        w2.advance(9)
        assert _texts(w2) == [], f"restored with 10 s to go, a timer fired after 9: {_texts(w2)}"
        again.arm("d", 5)  # a call after a restore leaves what was armed before it
        again.cancel("never-armed")
        w2.advance(1)
        assert _texts(w2) == ["a"], f"restored, 'a' did not fire at its remaining time: {_texts(w2)}"
        w2.advance(100)
        assert sorted(_texts(w2)) == ["a", "b", "d"], f"restored, the timers that fired are {_texts(w2)}"
        assert _texts(w2).count("a") == 1, "a restored timer fired twice"
        assert _texts(world) == [], "restoring into another inbox fired a timer in the first"
        world.advance(100)
        assert sorted(_texts(world)) == ["a", "b"], f"the original, left alone, fired {_texts(world)}"

    _run(s, scenario)


@invariant("TM-08", "Two sessions, and two agents, do not share timers: an id is armed and cancelled in its own.")
def _sessions_apart(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        one = _Bound(s, world, session="s1")
        two = _Bound(s, world, session="s2", plugin=s.make())
        other = _Bound(s, world, session="s1", agent="agent-b", plugin=s.make())
        for p in (one, two, other):
            p.arm("t", 10)
        one.cancel("t")
        world.advance(10)
        expected = sorted([("s2", AGENT, AGENT, "t"), ("s1", "agent-b", "agent-b", "t")])
        assert sorted(world.delivered()) == expected, (
            f"cancelling in one session or agent touched another, or a timer fired in another: {world.delivered()}"
        )

    _run(s, scenario)


_BAD_IDS = ["", None, 7, ["a"], {"id": "a"}, True]
_BAD_DELAYS = [-1, -0.001, math.nan, math.inf, -math.inf, True, None, [5], {"s": 5}]


@invariant("TM-09", "A call with a bad id or a bad delay arms nothing: the caller is told, and no timer fires.")
def _bad_arguments(s: TimerSubject) -> None:
    def scenario(world: Any) -> None:
        p = _Bound(s, world)
        calls = [(i, 5) for i in _BAD_IDS] + [("ok", d) for d in _BAD_DELAYS]
        for ident, after in calls:
            try:
                p.arm(ident, after)
            except Exception:  # noqa: BLE001, S110  (refusing with an error is a way to tell the caller)
                pass
        for args in ({"id": "ok"}, {"after_s": 5}, {}):
            try:
                p._call(s.set_tool, args)
            except Exception:  # noqa: BLE001, S110
                pass
        world.advance(1_000)
        assert world.delivered() == [], f"a call with bad arguments armed a timer that fired: {world.delivered()}"

    _run(s, scenario)


@invariant("TM-10", "It reads no clock of its own: what it does does not depend on the time of day.")
def _no_wall_clock(s: TimerSubject) -> None:
    def scenario(world: Any) -> list:
        p = _Bound(s, world)
        p.arm("a", 10)
        p.arm("b", 25.5)
        p.cancel("b")
        p.arm("c", 3)
        out = []
        for _ in range(8):
            world.advance(4)
            out.append(list(world.delivered()))
        return [out, sorted(world.timers_of(AGENT, SESSION).items()) if hasattr(world, "timers_of") else []]

    results = []
    for wall in (0.0, 1.7e9, 4.0e9):
        with (
            mock.patch.object(time, "time", lambda wall=wall: wall),
            mock.patch.object(time, "monotonic", lambda wall=wall: wall),
        ):
            results.append(_run(s, scenario))
    assert results[0] == results[1] == results[2], (
        "the same calls and the same injected time give different timers at different times of day"
    )


def _limited(s: TimerSubject, **settings: Any) -> Any:
    """A plugin made with limits (``max_timers``, ``max_after_s``): it declared them, so it takes them."""
    return s.make(**settings)


@invariant(
    "TM-11",
    "Its limits hold: past max_timers armed at once, or past max_after_s seconds, a call arms nothing and "
    "disturbs nothing; a replace is not a new timer, and a timer that fired or was cancelled frees its slot.",
)
def _bounded(s: TimerSubject) -> None:
    def longest(world: Any) -> None:
        p = _Bound(s, world, plugin=_limited(s, max_timers=3, max_after_s=100))
        for after in (100.001, 100.5, 101, 1e9, 1e300):
            p.arm("far", after)
        assert world.delivered() == [] and not world.timers_of(AGENT, SESSION), "a delay over max_after_s was armed"
        p.arm("edge", 100)
        world.advance(99.9)
        assert _texts(world) == [], "a delay of max_after_s fired early"
        world.advance(0.2)
        assert _texts(world) == ["edge"], f"a delay of exactly max_after_s did not fire: {_texts(world)}"

    def count(world: Any) -> None:
        p = _Bound(s, world, plugin=_limited(s, max_timers=3, max_after_s=100))
        for ident in ("a", "b", "c"):
            p.arm(ident, 10)
        for extra in ("d", "e", "d", "a" * 50):
            p.arm(extra, 10)
        p.arm("a", 30)  # an id that is armed is replaced, not added: allowed at the limit
        world.advance(10)
        assert sorted(_texts(world)) == ["b", "c"], f"over the limit, or at it, the timers fired are {_texts(world)}"
        world.advance(20)
        assert sorted(_texts(world)) == ["a", "b", "c"], f"the replaced timer, due at 30 s, gave {_texts(world)}"
        for ident in ("d", "e", "f"):  # three fired: three slots are free again
            p.arm(ident, 5)
        p.arm("g", 5)  # a fourth at once is over the limit
        world.advance(5)
        assert sorted(_texts(world)) == ["a", "b", "c", "d", "e", "f"], (
            f"slots of timers that fired were not freed, or the limit was passed: {_texts(world)}"
        )
        sent = len(world.delivered())
        for ident in ("h", "i", "j"):
            p.arm(ident, 5)
        p.cancel("i")
        p.arm("k", 5)  # the slot of a cancelled timer is free
        p.arm("l", 5)  # and no more than that
        world.advance(5)
        assert sorted(t for t in _texts(world)[sent:]) == ["h", "j", "k"], (
            f"after a cancel the timers fired are {_texts(world)[sent:]}"
        )

    _run(s, longest)
    _run(s, count)


class _NoWake(SimulatedInbox):
    """An inbox whose receive API starts no turn on a message: it cannot deliver a timer, so it keeps none."""

    def set_timer(self, agent_id: str, session: str, timer: str, seconds: float) -> bool:
        return False


class _NoInbox(SimulatedInbox):
    """An agent with no inbox at all."""

    def __init__(self) -> None:
        super().__init__()
        self.ctx = SimpleNamespace(agent_comm=SimpleNamespace(inbox=lambda _agent: None))


@invariant(
    "TM-12",
    "An agent that cannot receive a timer (its inbox starts no turn on a message, or it has no inbox) is told in "
    "the answer, with no error; nothing is armed, and the answer differs from the one for a timer that is armed.",
)
def _needs_a_waking_inbox(s: TimerSubject) -> None:
    def armed_answer(world: Any) -> Any:
        return _Bound(s, world).arm("t", 5)

    ok = _run(s, armed_answer)
    for make_world in (_NoWake, _NoInbox):
        world = make_world()
        p = _Bound(s, world)
        for ident in ("t", "wake up", "é"):
            try:
                got = p.arm(ident, 5)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(
                    f"{make_world.__name__}: arming raised {type(exc).__name__}, instead of telling the caller"
                ) from exc
            assert got != ok and isinstance(got, str) and got.strip(), (
                f"{make_world.__name__}: an agent that cannot receive a timer was answered {got!r}, "
                f"the same as for a timer that is armed ({ok!r})"
            )
        try:
            p.cancel("t")
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"{make_world.__name__}: cancel raised {type(exc).__name__}") from exc
        world.advance(1_000)
        assert world.delivered() == [], f"{make_world.__name__}: a timer fired though the inbox cannot deliver it"
        assert not world.timers_of(AGENT, SESSION), f"{make_world.__name__}: a timer is kept that cannot be delivered"


class RealInbox:
    """The real receive host as the timer's inbox, with an ``Inbox`` receive API that starts a turn on a message.

    The turn records what it was given and can be held (``hold``) while a timer comes due. Delays here are real but
    short (tens of milliseconds); nothing leaves the process."""

    def __init__(self) -> None:
        import threading

        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.receive_api.inbox import Inbox

        self.host = ReceiveHost(SessionTurnMailbox(), open_sessions={SESSION})
        self.turns: list[str] = []
        self.running = 0
        self.most_running = 0
        self.hold = threading.Event()
        self.hold.set()
        self.started = threading.Event()
        self._lock = threading.Lock()
        self.host.set_plugin(AGENT, Inbox())
        self.host.bind(AGENT, SESSION, self._turn)
        self.host.start_worker(AGENT, SESSION)
        self.ctx = SimpleNamespace(agent_comm=SimpleNamespace(inbox=lambda _agent: self.host))

    def _turn(self, text: str) -> str:
        with self._lock:
            self.running += 1
            self.most_running = max(self.most_running, self.running)
            self.turns.append(f"start:{text}")
        self.started.set()
        self.hold.wait(5)
        with self._lock:
            self.running -= 1
            self.turns.append(f"end:{text}")
        return "ok"

    def close(self) -> None:
        self.hold.set()
        self.host.close()


def _real_bound(s: TimerSubject, world: RealInbox) -> _Bound:
    return _Bound(s, world)


@invariant(
    "TM-13",
    "A pending timer keeps the inbox from being called quiet, so a run waits for it: while one is armed the inbox is "
    "busy, when the last is cancelled or has fired and its message is served it is quiet, and nothing is lost.",
)
def _inbox_stays_busy(s: TimerSubject) -> None:
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError

    world = RealInbox()
    try:
        p = _real_bound(s, world)
        assert world.host.quiet(), "the inbox is not quiet before any timer is armed"
        p.arm("later", 0.2)
        assert not world.host.quiet(), "a timer is armed and the inbox says it is quiet: a run would not wait for it"
        assert not world.host.async_idle(), "a timer is armed and the inbox says it is idle"
        try:
            world.host.wait_quiet(0.02)
        except AgentCommError:
            pass
        else:
            raise AssertionError("a run was released while a timer was pending")
        assert world.host.wait_quiet(5), "the run was not released once the timer fired"
        assert world.turns == ["start:later", "end:later"], f"the timer's message did not run once: {world.turns}"
        assert world.host.quiet(), "the inbox is not quiet after the timer was served"
        p.arm("gone", 30)
        assert not world.host.quiet(), "a timer 30 s away does not keep the inbox busy"
        p.cancel("gone")
        assert world.host.quiet(), "a cancelled timer keeps the inbox busy"
        for ident in ("x", "y", "z"):
            p.arm(ident, 0.05)
        assert world.host.wait_quiet(5)
        served = "\n".join(t for t in world.turns if t.startswith("start:"))
        for ident in ("x", "y", "z"):
            assert ident in served.replace("start:", "").split("\n"), (
                f"timer {ident!r} was not served before the run was released: {world.turns}"
            )
        assert world.host.quiet(), "the inbox is not quiet after all timers were served"
    finally:
        world.close()


@invariant(
    "TM-14",
    "A due timer waits behind the turn that is running, like any message: it starts no second turn, and runs, whole "
    "and once, after the running one ends.",
)
def _queues_behind_turn(s: TimerSubject) -> None:
    world = RealInbox()
    try:
        p = _real_bound(s, world)
        world.hold.clear()
        p.arm("first", 0.01)
        assert world.started.wait(5), "a due timer started no turn"
        p.arm("second", 0.01)  # due while the first turn is held
        time.sleep(0.3)
        assert world.most_running == 1, "a due timer started a second turn while one was running"
        assert world.turns == ["start:first"], f"the timer did not wait behind the running turn: {world.turns}"
        assert not world.host.quiet(), "the inbox is quiet with a timer's message waiting behind a turn"
        world.hold.set()
        assert world.host.wait_quiet(5), "the waiting timer never ran"
        assert world.turns == ["start:first", "end:first", "start:second", "end:second"], (
            f"the timers did not run one after the other, each once: {world.turns}"
        )
        assert world.most_running == 1
    finally:
        world.close()


@invariant(
    "TM-15",
    "A timer whose cancel said it was cancelled is never delivered: a cancel that lands while the timer fires is "
    "answered as not armed, and its message is delivered.",
)
def _cancel_races_fire(s: TimerSubject) -> None:
    """The cancel comes in after the host has decided the timer is due and before it queues the message."""
    world = RealInbox()
    try:
        p = _real_bound(s, world)
        p.arm("x", 30)
        cancelled = p.cancel("x")  # what the plugin says of a timer it dropped
        not_armed = p.cancel("x")  # and of one that is not armed
    finally:
        world.close()
    assert cancelled != not_armed, (
        f"a cancel of an armed timer and a cancel of one that is not armed are both answered {cancelled!r}: "
        "the caller cannot tell whether it cancelled"
    )
    world = RealInbox()
    try:
        p = _real_bound(s, world)
        said: list[Any] = []
        real_put = world.host.put

        def put(env, **kwargs):
            if not said:
                said.append(p.cancel(env.body))  # the cancel lands in the window
            return real_put(env, **kwargs)

        world.host.put = put
        p.arm("t", 0.01)
        assert world.host.wait_quiet(5), "the timer was never delivered"
        assert said, "the timer was due and the host queued no message for it"
        delivered = any(turn.startswith("start:") for turn in world.turns)
        if said[0] == cancelled:
            assert not delivered, (
                f"a cancel answered {said[0]!r}, as for a timer it cancelled, while the timer fired, "
                f"and the message was delivered: {world.turns}"
            )
        else:
            assert delivered, f"a cancel answered {said[0]!r} (not armed) while the timer fired and no message came"
        assert world.turns.count("start:t") <= 1, f"the timer's message ran more than once: {world.turns}"
        assert not world.host.timers_of(AGENT, SESSION), "a timer that fired is still armed"
        again = p.cancel("t")
        assert again == not_armed, f"a cancel after the timer fired answered {again!r}, not as not armed"
    finally:
        world.close()


@invariant(
    "TM-16",
    "A timer API the plugin did not declare is refused with a typed error and one trace event, and no timer is armed, "
    "cancelled or listed.",
)
def _undeclared_api_refused(s: TimerSubject) -> None:
    from mas.runtime.boundary.apis import declared_uses
    from mas.runtime.system_plugins.apis import DOORS

    world = s.open()
    cls = type(s.make())
    ctx = world.ctx
    args = {
        "timers.arm": ((ctx, AGENT, SESSION, "t", 30), {}),
        "timers.cancel": ((ctx, AGENT, SESSION, "t"), {}),
        "timers.list": ((ctx, AGENT, SESSION), {}),
    }
    try:
        for declared_set in (declared_uses(cls, "system_plugin"), frozenset()):
            bad = probe_undeclared(
                "system_plugin",
                cls.__name__,
                declared_set,
                DOORS,
                args=args,
                probe=lambda: (world.checkpoint(), world.delivered()),
            )
            assert not bad, "; ".join(bad)
    finally:
        world.close()


def declared(subject: TimerSubject) -> set[str]:
    """The optional features the plugin class declares: ``limits`` when its ``SETTINGS`` name both ceilings."""
    settings = getattr(type(subject.make()), "SETTINGS", ())
    return {"limits"} if {"max_timers", "max_after_s"} <= set(settings) else set()


def run_invariants(subject: TimerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("timer", declared(subject)))


class TimerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    set_tool: str = "timer_set"
    cancel_tool: str = "timer_cancel"

    def make_plugin(self, **settings):
        """A fresh plugin; the kit passes ``max_timers`` and ``max_after_s`` to check its limits."""
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class(**settings)

    def world(self):
        return SimulatedInbox()

    def _subject(self) -> TimerSubject:
        name = self.plugin_name or getattr(self.make_plugin(), "name", "") or type(self.make_plugin()).__name__
        return TimerSubject(self.make_plugin, name, self.world, self.set_tool, self.cancel_tool)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("timer", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
