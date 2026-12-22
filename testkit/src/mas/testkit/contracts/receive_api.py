#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The receive API conformance kit.

A receive API decides what happens to each message that reaches an agent: ``decide`` returns one action of a closed set,
``activate`` says when queued messages start a turn, ``take`` picks which ones the turn reads, ``render`` turns them
into the turn's input. The host owns the queue; the plugin only answers, from the message, a read-only view of the
inbox and of the agent. This kit asks every question over a grid of messages and states and checks the answers.

Run it from the command line, ``mas-ctl verify --plugin receive_api inbox``, or in pytest::

    class TestMyReceive(ReceiveApiConformance):
        plugin_class = MyReceive

Hooks (all optional): ``make_plugin()`` (default ``plugin_class()``).

A receive API declares, in ``USES``, what it does beyond the common contract: ``inbox.wake`` (it starts
a turn on a queued message), ``inbox.refuse`` (it declines or drops some) and ``delivery_order`` (default
``arrival``).
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.boundary.apis import declared_uses
from mas.runtime.boundary.receive_api import ACTIONS, AgentView, Decision, Envelope, InboxView
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class ReceiveApiSubject:
    make: Callable[[], Any]
    name: str


# What a registered receive API needs to be built (forward has to be told whom it forwards to).
REGISTERED_PARAMS: dict[str, dict] = {"forward": {"to": "b"}}


def subject_for(cls: type, plugin_name: str, params: dict) -> ReceiveApiSubject:
    """The subject of a registered receive API, built the way the kit's own registered-plugin test builds it."""
    given = {**REGISTERED_PARAMS.get(plugin_name, {}), **params}
    return ReceiveApiSubject(lambda **kw: cls(**{**given, **kw}), plugin_name)


def _env(n: int, *, body: str = "hello", **fields: str) -> Envelope:
    return Envelope(
        id=f"m{n}", session="s", sender="peer", recipient="me", sent_at=1000.0 + n, body=body, fields=fields
    )


MESSAGES = (
    _env(1),
    _env(2, intent="task"),
    _env(3, intent="ask", reply_to="x"),
    _env(4, intent="inform", channel="news"),
    _env(5, intent="publish"),
    _env(6, intent="steer"),
    _env(7, body=""),
    _env(8, body="x" * 100_000, intent="task"),
    _env(9, intent="no-such-intent", **{"x.owner.key": "v"}),
    _env(10, in_reply_to="m1", ttl_s="0"),
)
AGENTS = (AgentView("idle"), AgentView("running", turn_count=3), AgentView("running", turn_count=3, waiting=True))


def _views() -> list[InboxView]:
    pending = tuple(_env(100 + i, intent="task") for i in range(3))
    return [
        InboxView(depth=0, oldest_age_s=0.0),
        InboxView(depth=1, oldest_age_s=0.5, pending=pending[:1]),
        InboxView(depth=3, oldest_age_s=900.0, pending=pending),
    ]


def _grid():
    return itertools.product(MESSAGES, _views(), AGENTS)


@invariant("RC-01", "It decides every message in every state with one action of the closed set, and never raises.")
def _total(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for env, view, agent in _grid():
        decision = plugin.decide(env, view, agent)
        assert isinstance(decision, Decision), f"decide gave {type(decision).__name__}, not a Decision"
        assert decision.action in ACTIONS, f"decide gave the action {decision.action!r}"


@invariant("RC-02", "Its decisions are well formed: a queue position that exists, a reason when it declines.")
def _well_formed(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for env, view, agent in _grid():
        d = plugin.decide(env, view, agent)
        where = f"{env.fields.get('intent') or 'no intent'}, depth {view.depth}, {agent.status}"
        if d.action == "queue":
            ok = d.at in ("tail", "head") or (
                isinstance(d.at, int) and not isinstance(d.at, bool) and 0 <= d.at <= view.depth
            )
            assert ok, f"it queues at {d.at!r} ({where}), a place the inbox does not have"
        if d.action == "decline":
            assert d.reason.strip(), f"it declines without telling the caller why ({where})"
        if d.action == "forward":
            assert d.address.strip(), f"it forwards to no one ({where})"


@invariant("RC-03", "The same message in the same state gets the same decision from a fresh plugin.")
def _same_answer(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for env, view, agent in _grid():
        first = plugin.decide(env, view, agent)
        again = s.make().decide(env, view, agent)
        assert first == again, f"two decisions for one message: {first} then {again}"


@invariant("RC-04", "It takes only messages the inbox holds, each once, and none from an empty inbox.")
def _take(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for view in _views():
        taken = list(plugin.take(view))
        ids = [e.id for e in taken]
        assert len(set(ids)) == len(ids), f"it takes a message twice: {ids}"
        held = {e.id for e in view.pending}
        assert set(ids) <= held, f"it takes {sorted(set(ids) - held)}, which the inbox does not hold"
        if not view.pending:
            assert not taken, "it takes a message from an empty inbox"


@invariant("RC-05", "It starts a turn only when there is something to read: activate and take agree.")
def _activate_take(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for view, agent in itertools.product(_views(), AGENTS):
        active = plugin.activate(view, agent)
        assert isinstance(active, bool), f"activate gave {type(active).__name__}, not a bool"
        if active and view.pending:
            assert list(plugin.take(view)), "it starts a turn and takes no message: the turn would read nothing"
        if view.depth == 0 and not view.pending:
            assert not active, "it starts a turn on an empty inbox"


@invariant("RC-06", "It renders any batch to text, the same each time, and an empty batch without raising.")
def _render(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for batch in ((), MESSAGES[:1], MESSAGES):
        text = plugin.render(list(batch))
        assert isinstance(text, str), f"render gave {type(text).__name__}, not text"
        assert plugin.render(list(batch)) == text, "render changes between two calls"


@invariant("RC-07", "A call changes nothing the host handed it: the message, the views.")
def _no_mutation(s: ReceiveApiSubject) -> None:
    plugin = s.make()
    for env, view, agent in _grid():
        before = repr((env, view, agent))
        plugin.decide(env, view, agent)
        plugin.activate(view, agent)
        plugin.take(view)
        assert repr((env, view, agent)) == before, "it changed what the host gave it"


@invariant(
    "RC-08",
    "It is a Mealy machine with no hidden state: after other messages, a decision is what a fresh plugin gives.",
)
def _no_hidden_state(s: ReceiveApiSubject) -> None:
    used = s.make()
    for env, view, agent in _grid():
        got = used.decide(env, view, agent)
        used.activate(view, agent)
        used.take(view)
        assert got == s.make().decide(env, view, agent), "a plugin that has seen other messages decides differently"


MARK = "msg-{:03d}-end"
SETTLE_S = 10.0  # an upper bound: wait_quiet returns as soon as the inbox is quiet, so only a loaded machine waits long


@dataclass
class Run:
    """What the real inbox host did with one scripted stream of messages put to the plugin's agent ``b``."""

    places: dict[int, list[str]] = field(default_factory=dict)  # message number -> where it ended (one expected)
    turns: list[str] = field(default_factory=list)  # the text of each turn the agent ran, in order
    pending: list[int] = field(default_factory=list)  # the numbers still queued at the end
    started_while_waiting: int = 0  # turns that began while the agent waited for a delegation
    drained: bool = True
    error: str = ""
    ran_while_held: int = 0  # turns that ran while the run was paused


def _number(text: str) -> list[int]:
    return [i for i in range(100) if MARK.format(i) in text]


def _intent_env(n: int, intent: str) -> Envelope:
    fields = {"intent": intent} if intent else {}
    return Envelope(
        id=f"r{n}", session="s", sender="peer", recipient="b", sent_at=1000.0 + n, body=MARK.format(n), fields=fields
    )


# (phase, intent): the agent is idle in phase "idle", waits for a delegation in "wait", idle again in "after".
SCRIPT = (
    ("idle", "task"),
    ("idle", "inform"),
    ("idle", "publish"),
    ("idle", "ask"),
    ("idle", "inform"),
    ("wait", "task"),
    ("wait", "inform"),
    ("wait", "publish"),
    ("wait", "ask"),
    ("wait", "inform"),
    ("after", "publish"),
    ("after", "inform"),
    ("after", "task"),
)


def _wakes(plugin: Any) -> bool:
    return "inbox.wake" in declared_uses(type(plugin), "receive_api")


def _serve(host: ReceiveHost, plugin: Any) -> bool:
    if not _wakes(plugin):
        return True
    try:
        host.wait_quiet(SETTLE_S)
    except AgentCommError:
        return False
    return True


def _put(host: ReceiveHost, n: int, intent: str, run: Run, forwarded: list[str]) -> None:
    try:
        got = host.put(_intent_env(n, intent))
    except AgentCommError:
        run.places[n] = ["declined"]
        return
    if got == "dropped":
        run.places[n] = ["dropped"]
    elif MARK.format(n) in forwarded:
        run.places[n] = ["forwarded"]
    else:
        run.places[n] = []  # taken or queued: told from the turns and the inbox at the end


def play(make: Callable[[], Any], *, skip: frozenset[int] = frozenset(), life: str = "") -> Run:
    """Put :data:`SCRIPT` to a fresh plugin behind the real inbox host, without the messages in ``skip``.

    ``life`` is the lifecycle of the run: ``"pause"`` pauses it first, and resumes it once the stream was put."""
    plugin = make()
    run, forwarded = Run(), []
    host = ReceiveHost(
        SessionTurnMailbox(),
        open_sessions={"s"},
        forward=lambda env, **_: forwarded.append(env.body) or "forwarded",
    )

    def turn(text: str) -> str:
        run.turns.append(text)
        return "answer"

    host.set_plugin("b", plugin)
    host.bind("b", "s", turn)
    try:
        if _wakes(plugin):
            host.start_worker("b", "s")
        waiting = ExitStack()
        before = 0
        if life:
            host.pause()
        for n, (phase, intent) in enumerate(SCRIPT, start=1):
            if phase == "wait" and not waiting._exit_callbacks:
                before = len(run.turns)
                waiting.enter_context(host.waiting_on_call("b", "s", "", delegation=True))
            if phase == "after" and waiting._exit_callbacks:
                run.started_while_waiting = len(run.turns) - before
                waiting.close()
                if not life:  # what queued meanwhile is served as one batch before the next message: no race on it
                    run.drained = run.drained and _serve(host, plugin)
            if n not in skip:
                _put(host, n, intent, run, forwarded)
                if phase != "wait" and not life:  # a paused run drains only once it resumes
                    run.drained = run.drained and _serve(host, plugin)
        waiting.close()
        if life:
            time.sleep(0.1)  # a worker that wrongly starts a turn while paused shows itself here
            run.ran_while_held = len(run.turns)
            host.resume()
        run.drained = run.drained and _serve(host, plugin)
        run.pending = [i for e in host.view("b", "s").pending for i in _number(e.body)]
    except Exception as exc:  # the host is the judge of the plugin here: say what it saw
        run.error = f"{type(exc).__name__}: {exc}"
    finally:
        host.close()
    for text in run.turns:
        for i in range(100):
            run.places.setdefault(i, []).extend(["taken"] * text.count(MARK.format(i)))
    for i in run.pending:
        run.places.setdefault(i, []).append("queued")
    run.places = {i: where for i, where in run.places.items() if where or i in range(1, len(SCRIPT) + 1)}
    for i in range(1, len(SCRIPT) + 1):
        if i not in skip:
            run.places.setdefault(i, [])
    return run


def _checked(s: ReceiveApiSubject, skip: frozenset[int] = frozenset(), life: str = "") -> Run:
    run = play(s.make, skip=skip, life=life)
    assert not run.error, f"the inbox host failed with this plugin: {run.error}"
    return run


@invariant(
    "RC-09",
    "Every message put ends in exactly one place: taken by a turn, declined, dropped, forwarded or still queued.",
)
def _accounted(s: ReceiveApiSubject) -> None:
    run = _checked(s)
    for i, where in sorted(run.places.items()):
        assert len(where) == 1, f"message {i} ended {'nowhere (lost)' if not where else f'in {where}'}"


@invariant("RC-10", "Messages are taken in the order they arrived, unless the plugin declares another policy.")
def _arrival_order(s: ReceiveApiSubject) -> None:
    seen = [
        i for text in _checked(s).turns for i in sorted(_number(text), key=lambda i, t=text: t.index(MARK.format(i)))
    ]
    assert seen == sorted(seen), f"messages were read in the order {seen}, not the order they arrived"


@invariant("RC-11", "While the agent waits for a delegation, a message never starts a second turn.")
def _no_second_turn(s: ReceiveApiSubject) -> None:
    run = _checked(s)
    assert run.started_while_waiting == 0, (
        f"{run.started_while_waiting} turn(s) began while the agent waited for the answer of its delegation"
    )


@invariant("RC-12", "A refused message changes nothing: the others end as they would without it.")
def _refusal_is_clean(s: ReceiveApiSubject) -> None:
    full = _checked(s)
    refused = sorted(i for i, where in full.places.items() if where in (["declined"], ["dropped"]))
    assert refused, "it declares it refuses messages (refuses_messages = True) and refused none in the scripted stream"
    first = refused[0]
    without = _checked(s, frozenset({first}))
    for i, where in without.places.items():
        if i == first:
            continue
        assert where == full.places[i], f"message {i} ended {where} without message {first}, {full.places[i]} with it"
    assert without.turns == full.turns, f"the turns read differ once the refused message {first} is not put"


@invariant("RC-13", "Once the agent is idle and the host serves it, no queued message is left waiting for ever.")
def _nothing_starves(s: ReceiveApiSubject) -> None:
    run = _checked(s)
    assert run.drained, "the host did not drain the inbox in time"
    assert not run.pending, f"messages {run.pending} stayed queued after the agent was idle"


@invariant(
    "RC-14",
    "While the run is paused no turn starts and no message is lost; once it resumes every message put meanwhile "
    "ends in exactly one place and a queue that grew while paused is served in full, as if it had not been paused.",
)
def _paused_holds_and_keeps(s: ReceiveApiSubject) -> None:
    run = _checked(s, life="pause")
    assert run.ran_while_held == 0, f"{run.ran_while_held} turn(s) ran while the run was paused"
    for i, where in sorted(run.places.items()):
        assert len(where) == 1, f"message {i} ended {'nowhere (lost)' if not where else f'in {where}'} after the resume"
    if _wakes(s.make()):
        assert run.drained and not run.pending, f"messages {run.pending} stayed queued after the resume"


@invariant(
    "RC-15",
    "An inbox API the plugin did not declare (enqueue, refuse) is refused by the host with a typed error and one trace "
    "event, and the message is served by the host instead: never lost, never declined or dropped by the plugin.",
)
def _undeclared_inbox_api_refused(s: ReceiveApiSubject) -> None:
    from unittest import mock

    from mas.runtime.boundary import apis

    cls = type(s.make())
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
    try:
        env = _intent_env(1, "task")
        counts = host.counts
        for declared_set in (declared_uses(cls, "receive_api"), frozenset()):
            bad = probe_undeclared(
                "receive_api",
                cls.__name__,
                declared_set,
                host.inbox_doors(),
                args={
                    "inbox.enqueue": ((env, "tail", 0, "", ""), {}),
                    "inbox.refuse": ((env, Decision("drop")), {}),
                },
                probe=lambda: (
                    counts.enqueued,
                    counts.delivered,
                    counts.dropped,
                    counts.refused,
                    host.view("b", "s").depth,
                ),
            )
            assert not bad, "; ".join(bad)
    finally:
        host.close()

    class Undeclared(cls):  # type: ignore[valid-type, misc]
        """The plugin, declaring nothing, and trying each inbox API in turn."""

        USES = frozenset()
        wakes_on_enqueue = False
        refuses_messages = False
        tries = itertools.cycle(("decline", "queue", "drop"))

        def decide(self, env: Envelope, view: InboxView, agent: AgentView) -> Decision:
            del view, agent
            return {
                "decline": Decision("decline", reason="no"),
                "queue": Decision("queue"),
                "drop": Decision("drop"),
            }[next(self.tries)]

    events: list[dict[str, Any]] = []
    served: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s"})
    try:
        host.set_plugin("b", Undeclared(**REGISTERED_PARAMS.get(s.name, {})))
        host.bind("b", "s", lambda text: served.append(text) or "answer")
        with mock.patch.object(apis, "_emit", events.append):
            for n in (1, 2, 3):
                try:
                    host.put(_intent_env(n, "task"))
                except Exception as exc:  # noqa: BLE001  (the plugin's own decline must not reach the sender)
                    raise AssertionError(f"message {n} was refused to its sender: {type(exc).__name__}: {exc}") from exc
    finally:
        host.close()
    named = [e.get("api") for e in events if e.get("event") == apis.EVENT]
    assert named == ["inbox.refuse", "inbox.enqueue", "inbox.refuse"], f"the host traced {named}, not one refusal each"
    assert len(served) == 3, f"the host served {len(served)} of 3 messages the plugin could not refuse or queue"
    assert host.counts.refused == 0 and host.counts.dropped == 0, "a refusal the plugin did not declare was honoured"


def declared(subject: ReceiveApiSubject) -> set[str]:
    """The optional features the plugin class declares: ``delivery_order`` (default arrival), ``wakes_on_enqueue`` and
    ``refuses_messages``."""
    plugin = subject.make()
    out = set()
    if getattr(plugin, "delivery_order", "arrival") == "arrival":
        out.add("arrival_order")
    uses = declared_uses(type(plugin), "receive_api")
    if "inbox.wake" in uses:
        out.add("wakes_on_enqueue")
    if "inbox.refuse" in uses:
        out.add("refuses_messages")
    return out


def run_invariants(subject: ReceiveApiSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("receive_api", declared(subject)))


class ReceiveApiConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ReceiveApiSubject:
        return ReceiveApiSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("receive_api", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
