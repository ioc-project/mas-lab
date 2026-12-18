#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The turn end conformance kit.

A ``turn_end`` plugin says what a turn that finished with no termination of its own does: ``end(ctx)`` names the call to
make (or none), ``stop(done, elapsed_s)`` says whether a request has reached its bound before another turn starts, and
``check(agent, reach, spec)`` refuses, in one line, a setting that cannot run for an agent. The receive loop owns the
facts (one termination per turn, ids, counters, checkpoint); the plugin only chooses, and it must be pure.

The kit asks it over many contexts, and over the plugin as made and as made with the bounds it declares. A plugin
declares the settings it takes in its class attribute ``SETTINGS``: ``max_turns`` or ``max_s`` (request bounds),
``end`` with ``error`` (the call a turn with no termination makes), ``max_delegations`` with ``max_depth`` (delegation
bounds). It is held to the invariants of the settings it declares.

Run it from the command line, ``mas-ctl verify --plugin turn_end default``, or in pytest::

    class TestMyTurnEnd(TurnEndConformance):
        plugin_class = MyTurnEnd
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from mas.runtime.boundary.send_api import AddressView
from mas.runtime.boundary.turn_end import ERROR, NO_SEND, EndCall, Stop, TurnContext, TurnEndError
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


def _unwrap(make: Callable[..., Any]) -> Callable[..., Any] | None:
    """The class and params a ``lambda: cls(**params)`` closes over, so arguments can be added to the call."""
    cells = [c.cell_contents for c in (getattr(make, "__closure__", None) or ())]
    cls = next((c for c in cells if isinstance(c, type)), None)
    params = next((c for c in cells if isinstance(c, dict)), {})
    return (lambda **kw: cls(**{**params, **kw})) if cls is not None else None


@dataclass
class TurnEndSubject:
    make: Callable[..., Any]
    name: str

    def plugin(self, **kw: Any) -> Any:
        """A fresh plugin; with *kw* when it takes them (``TypeError`` when it does not)."""
        try:
            return self.make(**kw)
        except TypeError:
            base = _unwrap(self.make)
            if base is None or not kw:
                raise
            return base(**kw)

    def settings(self) -> frozenset[str]:
        """The settings the plugin class declares (``SETTINGS``)."""
        return frozenset(getattr(type(self.plugin()), "SETTINGS", ()))

    def variants(self) -> list[Any]:
        """The plugin as made, and made with the bounds it declares."""
        settings = self.settings()
        out = [self.plugin()]
        for kw in (
            {"max_turns": 3},
            {"max_s": 5.0},
            {"max_turns": 2, "max_s": 30.0, "max_delegations": 2, "max_depth": 3},
        ):
            if set(kw) <= settings:
                out.append(self.plugin(**kw))
        return out


CONTEXTS = [
    TurnContext(outcome=o, sender=s, error=e)
    for o in (NO_SEND, ERROR)
    for s in ("", "user", "agent-a", "é密🔑", "x" * 500)
    for e in ("", "boom", "line one\nline two", "y" * 10_000)
]
DONE = (0, 1, 2, 3, 4, 5, 10, 100, 10**6)
ELAPSED = (0.0, 0.5, 1.0, 4.99, 5.0, 30.0, 3600.0, 1e9)
AGENTS = ("a", "b", "", "ghost", "é", "a b", "x" * 300)
REACHES: list[Mapping[str, AddressView]] = [
    {},
    {"a": AddressView()},
    {"a": AddressView(peers=("b",)), "b": AddressView(peers=("a",))},
    {"a": AddressView(peers=("b", "c"), groups={"g": ("b", "c")}), "b": AddressView(peers=("a",)), "c": AddressView()},
]
SPECS: list[Mapping[str, Any] | None] = [
    None,
    {},
    {"name": "a"},
    {"send_api": [{"type": "send"}]},
    {"turn_end": {"type": "x"}},
]


@invariant("TE-01", "end answers None or a call with a tool name and a mapping of arguments, for any turn that ended.")
def _end_typed(s: TurnEndSubject) -> None:
    for p in s.variants():
        for ctx in CONTEXTS:
            got = p.end(ctx)
            if got is None:
                continue
            assert isinstance(got, EndCall), (
                f"end({ctx.outcome!r}) answered a {type(got).__name__}, not an EndCall or None"
            )
            assert isinstance(got.name, str) and got.name.strip(), f"end({ctx.outcome!r}) names no tool: {got.name!r}"
            assert isinstance(got.args, Mapping), f"end({ctx.outcome!r}) gave arguments that are not a mapping"


@invariant(
    "TE-02",
    "It is pure: end and stop are functions of their arguments; after other calls it answers as a fresh plugin does.",
)
def _pure(s: TurnEndSubject) -> None:
    used_set, fresh_set = s.variants(), s.variants()
    for used, fresh in zip(used_set, fresh_set, strict=True):
        for ctx in CONTEXTS:
            assert used.end(ctx) == fresh.end(ctx), (
                f"end({ctx.outcome!r}) differs between a used plugin and a fresh one"
            )
            assert used.end(ctx) == used.end(ctx), f"end({ctx.outcome!r}) is not the same twice"
        for done in DONE:
            for elapsed in ELAPSED:
                assert used.stop(done, elapsed) == fresh.stop(done, elapsed), (
                    f"stop({done}, {elapsed}) differs between a used plugin and a fresh one"
                )


@invariant("TE-03", "stop answers None or a Stop with a reason, for any count of turns and any time.")
def _stop_typed(s: TurnEndSubject) -> None:
    for p in s.variants():
        for done in DONE:
            for elapsed in ELAPSED:
                got = p.stop(done, elapsed)
                assert got is None or isinstance(got, Stop), f"stop({done}, {elapsed}) answered a {type(got).__name__}"
                assert got is None or (isinstance(got.reason, str) and got.reason.strip()), (
                    f"stop({done}, {elapsed}) gives no reason"
                )


@invariant("TE-04", "A request that is stopped stays stopped: more turns or more time never lifts a stop.")
def _monotone(s: TurnEndSubject) -> None:
    for p in s.variants():
        for d1 in DONE:
            for e1 in ELAPSED:
                if p.stop(d1, e1) is None:
                    continue
                for d2 in DONE:
                    for e2 in ELAPSED:
                        if d2 >= d1 and e2 >= e1:
                            assert p.stop(d2, e2) is not None, (
                                f"stopped at ({d1} turns, {e1} s) but not at ({d2} turns, {e2} s)"
                            )


@invariant("TE-05", "A request that has run no turn and waited no time is never stopped: its first turn runs.")
def _first_turn(s: TurnEndSubject) -> None:
    for p in s.variants():
        assert p.stop(0, 0.0) is None, "a request with no turn and no time is already stopped"


@invariant(
    "TE-06", "The bound it is given is the bound it enforces: stop at max_turns turns or max_s seconds, not before."
)
def _bound_exact(s: TurnEndSubject) -> None:
    settings = s.settings()
    for n in (1, 2, 5) if "max_turns" in settings else ():
        p = s.plugin(max_turns=n)
        assert p.stop(n - 1, 0.0) is None, f"max_turns={n}: stopped after {n - 1} turns"
        assert p.stop(n, 0.0) is not None, f"max_turns={n}: not stopped after {n} turns"
        assert p.stop(n + 7, 0.0) is not None, f"max_turns={n}: not stopped after {n + 7} turns"
        assert p.stop(0, 1e9) is None, f"max_turns={n}: stopped by time, which it was not given"
    for t in (0.5, 5.0, 60.0) if "max_s" in settings else ():
        p = s.plugin(max_s=t)
        assert p.stop(0, t - 0.001) is None, f"max_s={t}: stopped before {t} s"
        assert p.stop(0, t) is not None, f"max_s={t}: not stopped at {t} s"
        assert p.stop(10**6, 0.0) is None, f"max_s={t}: stopped by turns, which it was not given"


def _one_line(exc: Exception) -> bool:
    return "\n" not in str(exc) and str(exc).strip() != ""


@invariant("TE-07", "check refuses with TurnEndError and one line, never another error, for any agent, reach and spec.")
def _check_errors(s: TurnEndSubject) -> None:
    for p in s.variants():
        for agent in AGENTS:
            for reach in REACHES:
                for spec in SPECS:
                    try:
                        got = p.check(agent, copy.deepcopy(reach), copy.deepcopy(spec))
                    except TurnEndError as exc:
                        assert _one_line(exc), f"check({agent!r}) refused with {str(exc)!r}: not one line of text"
                    except Exception as exc:
                        raise AssertionError(
                            f"check({agent!r}, {dict(reach)!r}) raised {type(exc).__name__}: {exc}"
                        ) from exc
                    else:
                        assert got is None, f"check({agent!r}) answered {got!r}: it returns nothing or raises"


@invariant("TE-08", "It changes nothing it is given: the turn context, the reach and the spec stay as they were.")
def _no_mutation(s: TurnEndSubject) -> None:
    for p in s.variants():
        for ctx in CONTEXTS[:6]:
            before = copy.deepcopy(ctx)
            p.end(ctx)
            assert ctx == before, "end changed its turn context"
        for reach in REACHES:
            for spec in SPECS:
                r, sp = copy.deepcopy(reach), copy.deepcopy(spec)
                try:
                    p.check("a", r, sp)
                except TurnEndError:
                    pass
                assert r == reach, "check changed the reach it was given"
                assert sp == spec, "check changed the spec it was given"


@invariant(
    "TE-09",
    "A setting it cannot run is refused at construction: an unknown parameter, a bad bound, a malformed call.",
)
def _refuses(s: TurnEndSubject) -> None:
    settings = s.settings()
    try:
        s.plugin(__nope__=1)
    except (TurnEndError, TypeError):
        pass
    else:
        raise AssertionError("an unknown parameter was accepted")
    bad = {
        "max_turns": (0, -1, True, 1.5, "3", [3]),
        "max_s": (0, -1.0, True, "x", float("nan"), [1]),
        "max_delegations": (-1, True, 1.5, "2"),
        "max_depth": (0, -1, True, 1.5, "2"),
        "end": ("reply", 5, ["send"], {"call": ""}, {"call": "send", "extra": 1}, {"call": "send", "with": "x"}, {}),
        "error": ("reply", 5, ["send"], {"call": "  "}, {"with": {}}),
    }
    good = {
        "max_turns": 2,
        "max_s": 2.0,
        "max_delegations": 1,
        "max_depth": 2,
        "end": {"call": "reply"},
        "error": {"call": "reply"},
    }
    for param, values in bad.items():
        if param not in settings:
            continue
        s.plugin(**{param: good[param]})
        for value in values:
            try:
                s.plugin(**{param: value})
            except TurnEndError:
                continue
            except Exception as exc:
                raise AssertionError(f"{param}={value!r} raised {type(exc).__name__}, not TurnEndError") from exc
            if isinstance(value, float) and math.isnan(value):
                raise AssertionError(f"{param}=nan was accepted: a bound that never fires")
            raise AssertionError(f"{param}={value!r} was accepted")


_SEND_SPEC: Mapping[str, Any] = {"communication": {"send_api": [{"type": "send"}, {"type": "delegate_to"}]}}
_ENDS_BY_SEND = {"call": "send", "with": {"to": "b", "end": True}}
_REACH_AB: Mapping[str, AddressView] = {
    "a": AddressView(peers=("b",)),
    "b": AddressView(peers=("a", "c")),
    "c": AddressView(),
}


def _configured(s: TurnEndSubject, **kw: Any) -> Any:
    """The plugin made with *kw* (settings it declares); a refusal at construction is returned too."""
    try:
        return s.plugin(**kw)
    except TurnEndError as exc:
        return exc


def _resolved(call: EndCall, who: str) -> None:
    """What the send APIs of an agent make of *call*: a send that ends the turn, or a failure of the plugin."""
    from mas.library.standard.plugins.send_api.builtin import Reply
    from mas.runtime.boundary.send_api import build_send_api

    apis = [*build_send_api(_SEND_SPEC), Reply()]
    api = next((a for a in apis if a.owns(call.name)), None)
    assert api is not None, f"{who}: the call {call.name!r} is a tool of no send API of the agent"
    made = api.resolve(call.name, {"message": "-", **call.args})
    assert not isinstance(made, str), f"{who}: the call {call.name!r} {dict(call.args)} is refused by its tool: {made}"
    assert made.ends, f"{who}: the call {call.name!r} {dict(call.args)} does not end the turn: it is not a termination"


@invariant(
    "TE-10",
    "The call it names ends the turn: a tool of the agent's send APIs that is a termination (a reply, or a send "
    "that ends); a call that does not end it, or is no tool, is refused by check.",
)
def _end_ends_the_turn(s: TurnEndSubject) -> None:
    seen = 0  # the calls it named
    configs: list[dict[str, Any]] = [
        {},
        {"end": {"call": "reply"}, "error": {"call": "reply"}},
        {"end": _ENDS_BY_SEND, "error": _ENDS_BY_SEND},
    ]
    for kw in configs:
        p = _configured(s, **kw)
        if isinstance(p, Exception):
            continue
        for ctx in CONTEXTS[:: max(1, len(CONTEXTS) // 12)]:
            call = p.end(ctx)
            if call is not None:
                seen += 1
                _resolved(call, f"end({ctx.outcome!r}) of {kw or 'the plugin as made'}")
        if kw:
            try:
                p.check("a", copy.deepcopy(_REACH_AB), copy.deepcopy(_SEND_SPEC))
            except TurnEndError as exc:
                raise AssertionError(f"check refuses a call that ends the turn ({kw['end']}): {exc}") from None
    for bad in (
        {"call": "send", "with": {"to": "b"}},  # a send that does not end the turn
        {"call": "send", "with": {"to": "b", "end": False}},
        {"call": "no_such_tool"},
    ):
        p = _configured(s, end=bad)
        if isinstance(p, TurnEndError):
            continue
        try:
            p.check("a", copy.deepcopy(_REACH_AB), copy.deepcopy(_SEND_SPEC))
        except TurnEndError:
            continue
        raise AssertionError(f"the call {bad} does not end the turn, and check let it through")
    assert seen, "it declares the end and error settings and names no call for any turn that ended"


@invariant(
    "TE-11",
    "An answer that goes round agents with no bound is refused by check; with max_turns or max_s it is let "
    "through, and so is an answer that does not lead back to the agent.",
)
def _no_round_without_bound(s: TurnEndSubject) -> None:
    base = _configured(s, end=_ENDS_BY_SEND)
    assert not isinstance(base, Exception), f"the plugin refuses an end call that ends the turn: {base}"
    settings = s.settings()
    rings: list[Mapping[str, AddressView]] = [
        {"a": AddressView(peers=("b",)), "b": AddressView(peers=("a",))},
        {"a": AddressView(peers=("b",)), "b": AddressView(peers=("c",)), "c": AddressView(peers=("a",))},
        {
            "a": AddressView(peers=("b",)),
            "b": AddressView(peers=("c",)),
            "c": AddressView(peers=("d",)),
            "d": AddressView(peers=("a",)),
        },
    ]
    straight: list[Mapping[str, AddressView]] = [
        {"a": AddressView(peers=("b",)), "b": AddressView()},
        {"a": AddressView(peers=("b",)), "b": AddressView(peers=("c",)), "c": AddressView()},
        {"a": AddressView(peers=("b",)), "b": AddressView(peers=("c",)), "c": AddressView(peers=("b",))},
    ]
    for reach in rings:
        try:
            base.check("a", copy.deepcopy(reach), copy.deepcopy(_SEND_SPEC))
        except TurnEndError:
            pass
        else:
            raise AssertionError(f"an answer that goes round {len(reach)} agents with no bound was let through")
        for bound in ({"max_turns": 3}, {"max_s": 30.0}):
            if not set(bound) <= settings:
                continue
            p = _configured(s, end=_ENDS_BY_SEND, **bound)
            if isinstance(p, TurnEndError):
                raise AssertionError(f"the plugin refuses {bound} with an end call")
            try:
                p.check("a", copy.deepcopy(reach), copy.deepcopy(_SEND_SPEC))
            except TurnEndError as exc:
                raise AssertionError(f"a ring bounded by {bound} was refused: {exc}") from None
    for reach in straight:
        try:
            base.check("a", copy.deepcopy(reach), copy.deepcopy(_SEND_SPEC))
        except TurnEndError as exc:
            raise AssertionError(f"an answer that never comes back to the agent was refused: {exc}") from None
    answers_user = _configured(s, end={"call": "reply"})
    if not isinstance(answers_user, Exception):
        for reach in rings:
            try:
                answers_user.check("a", copy.deepcopy(reach), copy.deepcopy(_SEND_SPEC))
            except TurnEndError as exc:
                raise AssertionError(f"a reply to the sender was refused as a ring: {exc}") from None


class _Host:
    """The real receive host with the plugin as the turn end of agent ``a``, and a stand-in for the send tool that
    applies the real rules of a send (``check_end``, ``note_end``) and records what it was asked to send."""

    def __init__(self, plugin: Any) -> None:
        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.send_api.builtin import Reply
        from mas.runtime.boundary.send_api import build_send_api

        self.sent: list[tuple[str, bool]] = []
        self.plugin = plugin
        self.host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
        self._apis = [*build_send_api(_SEND_SPEC), Reply()]
        self.host.set_turn_end("a", plugin, call=self.call)

    def call(self, name: str, args: Mapping[str, Any], headers: Mapping[str, str] | None = None) -> str:
        from mas.library.standard.lib.comm.turn_end import END_HEADER, check_end, current_turn_id, note_end

        api = next((a for a in self._apis if a.owns(name)), None)
        if api is None:
            return f"[send] {name!r} is no tool"
        made = api.resolve(name, dict(args))
        if isinstance(made, str):
            return made
        marks = {END_HEADER: "1"} if made.ends else {}
        check_end("a", made.target, marks)
        note_end("a", made.target, made.intent, current_turn_id("a"), marks)
        self.sent.append((name, made.ends))
        return "ok"

    def turn(self, run: Callable[[str], Any], *, delegated: bool = False, sender: str = "b") -> Any:
        from mas.runtime.boundary.agentcomm.protocol import bound_inbound

        with bound_inbound(sender=sender, intent="task"):
            return self.host._run_counted(("a", "s"), run, "go", delegated=delegated, trace="0" * 32)

    def close(self) -> None:
        self.host.close()


@invariant(
    "TE-12",
    "On the real receive loop, a turn is ended once: the plugin's call is made once, after the whole turn, only for a "
    "turn that has no termination of its own, and a turn that ended itself, or answers its caller, or is over, "
    "sends no more.",
)
def _one_termination(s: TurnEndSubject) -> None:
    from mas.library.standard.lib.comm.turn_end import END_HEADER, check_end, note_end
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError

    chosen = s.plugin()
    if "end_call" in declared(s):
        chosen = _configured(s, end=_ENDS_BY_SEND, error=_ENDS_BY_SEND)
        assert not isinstance(chosen, Exception), f"the plugin refuses an end call that ends the turn: {chosen}"
    ends = chosen.end(TurnContext(NO_SEND, "b", ""))
    fails = chosen.end(TurnContext(ERROR, "b", "boom"))

    def silent(text: str) -> str:  # a turn that sends nothing
        return "result"

    def self_ended(text: str) -> str:  # a turn that ends itself with a send
        note_end("a", "c", "task", "m1", {END_HEADER: "1"})
        return "result"

    def breaks(text: str) -> str:
        raise RuntimeError("boom")

    h = _Host(chosen)
    try:
        h.turn(silent)
        assert h.sent == ([(ends.name, True)] if ends is not None else []), (
            f"a turn that sent nothing made {h.sent}; the plugin's call is {ends}"
        )
    finally:
        h.close()
    h = _Host(s.plugin())
    try:
        h.turn(self_ended)
        assert h.sent == [], f"a turn that ended itself was ended again by the plugin's call: {h.sent}"
    finally:
        h.close()
    h = _Host(chosen)
    try:
        try:
            h.turn(breaks)
        except Exception:  # noqa: BLE001  (a failure no call routes goes up)
            assert fails is None, "a failed turn raised although the plugin names a call for a failure"
        else:
            assert fails is not None, "a failed turn that the plugin routes nowhere was swallowed"
        assert len(h.sent) <= 1, f"a failed turn was ended {len(h.sent)} times"
        assert h.sent == ([(fails.name, True)] if fails is not None else []), f"a failed turn made {h.sent}"
    finally:
        h.close()
    h = _Host(chosen)
    try:  # a delegated turn answers its caller: its answer is its termination, it may not end by a send
        seen: list[str] = []

        def delegated(text: str) -> str:
            try:
                check_end("a", "c", {END_HEADER: "1"})
            except AgentCommError:
                seen.append("refused")
            return "answer"

        h.turn(delegated, delegated=True)
        assert seen == ["refused"], "a delegated turn was allowed to end by a send"
        assert h.sent == [], f"a delegated turn was ended by the plugin's call: {h.sent}"
    finally:
        h.close()
    h = _Host(chosen)
    try:  # a turn that passed its token sends nothing more
        later: list[str] = []

        def over(text: str) -> str:
            note_end("a", "c", "task", "m1", {END_HEADER: "1"})
            try:
                check_end("a", "d", {})
            except AgentCommError:
                later.append("refused")
            return "result"

        h.turn(over)
        assert later == ["refused"], "a send after the turn's termination was allowed"
    finally:
        h.close()


@invariant(
    "TE-13",
    "The bounds it was made with are the ones the receive loop enforces: past max_delegations answers left open, or "
    "past max_depth, a delegation is refused with a reason and changes nothing; with none given, none is bounded.",
)
def _delegation_bounds(s: TurnEndSubject) -> None:
    from mas.library.standard.lib.comm.receive_host import sender_waits
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError, bound_depth

    def waits(h: _Host, n: int) -> None:
        from contextlib import ExitStack

        with ExitStack() as open_:
            for _ in range(n):
                open_.enter_context(sender_waits(h.host, "a", "s", "task"))

    for limit in (0, 1, 2, 3):
        h = _Host(s.plugin(max_delegations=limit))
        try:
            waits(h, limit)  # exactly the limit is let through
            try:
                waits(h, limit + 1)
            except AgentCommError as exc:
                assert str(exc).strip(), "a delegation past max_delegations is refused with no reason"
            else:
                raise AssertionError(f"{limit + 1} open delegations went through max_delegations={limit}")
            waits(h, limit)  # the refusal changed nothing: the same number is still let through
        finally:
            h.close()
    for depth in (1, 2, 4):
        h = _Host(s.plugin(max_depth=depth))
        try:
            for here in range(depth + 2):
                with bound_depth(here):
                    try:
                        waits(h, 1)
                    except AgentCommError as exc:
                        assert here >= depth and str(exc).strip(), (
                            f"a delegation at depth {here} was refused under max_depth={depth}: {exc}"
                        )
                    else:
                        assert here < depth, f"a delegation at depth {here} went through max_depth={depth}"
        finally:
            h.close()
    h = _Host(s.plugin())
    try:
        with bound_depth(40):
            waits(h, 20)  # nothing given, nothing bounded
    finally:
        h.close()


def declared(subject: TurnEndSubject) -> set[str]:
    """The optional features the plugin class declares, from the settings it names in ``SETTINGS``."""
    settings = subject.settings()
    out = set()
    if settings & {"max_turns", "max_s"}:
        out.add("request_bounds")
    if {"end", "error"} <= settings:
        out.add("end_call")
    if {"max_delegations", "max_depth"} <= settings:
        out.add("delegation_bounds")
    return out


def run_invariants(subject: TurnEndSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("turn_end", declared(subject)))


class TurnEndConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> TurnEndSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return TurnEndSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("turn_end", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
