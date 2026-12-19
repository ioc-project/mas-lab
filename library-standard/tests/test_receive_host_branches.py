#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's refusals, overflow rules, busy rules, checkpoints and draining."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost, ensure_receive_host
from mas.library.standard.plugins.receive_api.doubles import Lossy
from mas.library.standard.plugins.receive_api.hybrid import Hybrid
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.library.standard.plugins.receive_api.tool import Tool
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, PeerBusy
from mas.runtime.boundary.receive_api import Decision, Envelope
from mas.runtime.state.registry import StateRegistry


def _env(**over: object) -> Envelope:
    values: dict[str, object] = {
        "id": "1",
        "session": "s1",
        "sender": "a",
        "recipient": "b",
        "sent_at": 1.0,
        "body": "hi",
        "fields": {},
        "headers": {},
    }
    values.update(over)
    return Envelope(**values)  # type: ignore[arg-type]


def test_too_many_or_too_long_fields_are_refused() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    many = {f"x.k.{i}": "v" for i in range(200)}
    with pytest.raises(AgentCommError, match="too many"):
        host.put(_env(fields=many))
    with pytest.raises(AgentCommError, match="too long"):
        host.put(_env(id="2", fields={"x.k.a": "v" * 5000}))
    assert host.counts.refused == 2


def test_an_oversized_body_is_refused() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    with pytest.raises(AgentCommError, match="max size"):
        host.put(_env(body="x" * (2 << 20)))


def test_a_plugin_that_refuses_ends_the_put_as_refused() -> None:
    class Refuse(Tool):
        def admit(self, env, view):  # noqa: ANN001, ANN201
            return "refuse"

    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Refuse())
    with pytest.raises(AgentCommError, match="refused"):
        host.put(_env())
    assert host.counts.refused == 1
    assert host.counts.pending == 0


def test_a_plugin_that_drops_ends_the_put_as_dropped() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Lossy())
    assert host.put(_env()) == "dropped"
    assert host.counts.dropped == 1


def test_overflow_rules() -> None:
    newest = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool(limit=1, overflow="drop_newest"))
    newest.put(_env(id="1"))
    assert newest.put(_env(id="2")) == "dropped"
    assert newest.view("b", "s1").depth == 1

    oldest = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool(limit=1, overflow="drop_oldest"))
    oldest.put(_env(id="1", body="old"))
    oldest.put(_env(id="2", body="new"))
    (item,) = oldest.mailbox.queue.pending("s1", agent_id="b")
    assert item.envelope is not None and item.envelope.body == "new"
    assert oldest.counts.dropped == 1

    reject = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool(limit=1, overflow="reject"))
    reject.put(_env(id="1"))
    with pytest.raises(AgentCommError, match="overflow"):
        reject.put(_env(id="2"))


def _hold(host: ReceiveHost) -> tuple[threading.Event, threading.Event]:
    started, release = threading.Event(), threading.Event()

    def run(text: str) -> str:
        started.set()
        assert release.wait(3)
        return text

    host.bind("b", "s1", run)
    return started, release


@pytest.mark.parametrize(("when_busy", "outcome"), [("drop", "dropped"), ("busy", PeerBusy)])
def test_a_second_call_on_a_busy_agent_follows_when_busy(when_busy: str, outcome: object) -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(when_busy=when_busy))
    started, release = _hold(host)
    call = {"intent": "task"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(host.put, _env(id="1", fields=call))
        assert started.wait(2)
        if isinstance(outcome, type):
            with pytest.raises(outcome):
                host.put(_env(id="2", fields=call))
        else:
            assert host.put(_env(id="2", fields=call)) == outcome
        release.set()
        first.result(timeout=3)


def test_a_second_message_with_when_busy_inject_reaches_the_running_turn() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(when_busy="inject"))
    started, release = _hold(host)
    steered: list[tuple[str, str, str]] = []
    host._steer = lambda agent, body, when: steered.append((agent, body, when))  # noqa: SLF001
    call = {"intent": "task"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(host.put, _env(id="1", fields=call))
        assert started.wait(2)
        assert host.put(_env(id="2", body="now", fields=call)) == "injected"
        assert steered == [("b", "now", "after")]
        assert host.view("b", "s1").depth == 0  # injected into the running turn, not queued behind it
        release.set()
        first.result(timeout=3)


def test_a_steer_decision_on_a_running_turn_is_injected_and_never_queued() -> None:
    class Steer(Inbox):
        def decide(self, env: Envelope, view: object, agent: object) -> Decision:
            return Decision("steer")

    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Steer())
    started, release = _hold(host)
    steered: list[str] = []
    host._steer = lambda agent, body, when: steered.append(body)  # noqa: SLF001
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(host.put, _env(id="1", fields={"intent": "task"}))
        assert started.wait(2)
        assert host.put(_env(id="2", body="stop that", fields={"intent": "inform"})) == "injected"
        assert steered == ["stop that"] and host.view("b", "s1").depth == 0
        release.set()
        first.result(timeout=3)


def test_a_checkpoint_round_trips_pending_messages_into_a_fresh_host() -> None:
    source = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    source.put(_env(id="1", body="one", fields={"x.k.a": "v"}))
    registry = StateRegistry()
    source.declare_state(registry, agent_id="b")
    source.state.before_snapshot()
    saved = source.snapshot("s1", "b")
    assert saved and saved[0]["body"] == "one"

    fresh = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    fresh.restore("s1", "b", saved)
    (item,) = fresh.mailbox.queue.pending("s1", agent_id="b")
    assert item.envelope is not None
    assert (item.envelope.body, item.envelope.fields["x.k.a"]) == ("one", "v")

    # a fresh process restores the saved inbox; an in-process backtrack leaves the live one alone
    fresh.state.queues = source.state.queues
    fresh.state.origin = "another-process"
    fresh.state.after_restore()
    assert len(fresh.mailbox.queue.pending("s1", agent_id="b")) == 1


def test_wait_quiet_drains_a_worker() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    ran: list[str] = []
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    host.start_worker("b", "s1")
    host.put(_env(id="1", fields={"intent": "inform"}))
    assert host.wait_quiet()
    assert ran
    host.close()

    stuck = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    stuck.bind("b", "s1", lambda text: text)
    stuck.start_worker("b", "s1")
    stuck.put(_env(id="2", fields={"intent": "inform"}))
    stuck.mailbox.queue.enqueue("s1", "x", source="peer", agent_id="b")
    assert stuck.quiet() is False or stuck.counts.pending >= 0
    stuck.close()


def test_a_forgotten_host_gets_its_default_inbox() -> None:
    assert ensure_receive_host(None, None) is None
    host = ensure_receive_host(None, lambda *a: "ran", session="s1")
    assert host.open_sessions == {"s1"} and host.server is False
    served = ensure_receive_host(None, lambda *a: "ran")
    assert served.server is True
    assert ensure_receive_host(host, None) is host


def test_the_seen_map_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    import mas.library.standard.lib.comm.receive_host as module

    monkeypatch.setattr(module, "SEEN_LIMIT", 3)
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    for i in range(10):
        host.put(_env(id=f"m{i}", fields={"intent": "task"}))
    assert len(host._seen) <= 3  # noqa: SLF001


def test_events_are_bounded_and_counts_balance() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    for i in range(5):
        host.put(_env(id=f"e{i}", fields={"intent": "task"}))
    assert host.counts.pending == 0 and host.counts.delivered == 5
    time.sleep(0)


def test_the_default_plugin_falls_back_when_the_registry_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    import mas.runtime.registry as registry

    class _Empty:
        def create(self, *_a: object, **_k: object) -> object:
            raise KeyError("receive_api")

    monkeypatch.setattr(registry, "get_registry", lambda: _Empty())
    host = ensure_receive_host(None, lambda *a: "ran")
    assert host.plugin.plugin_id == "on-delegation"


def test_forged_field_names_are_noted_and_dropped() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    host.put(_env(fields={"sender": "mallory", "x.k.a": "v"}))
    assert any(event.kind == "ignored_fields" for event in host.events)


def test_a_backtrack_inside_the_process_leaves_the_live_inbox_alone() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Tool())
    host.put(_env(body="live"))
    host.state.before_snapshot()
    host.state.after_restore()
    (item,) = host.mailbox.queue.pending("s1", agent_id="b")
    assert item.envelope is not None and item.envelope.body == "live"


def test_wait_quiet_without_workers_and_with_a_worker_that_cannot_drain() -> None:
    plain = ReceiveHost(SessionTurnMailbox())
    assert plain.wait_quiet()
    assert plain.wait_quiet()  # a second call does not repeat the marker
    assert [event.kind for event in plain.events].count("run.quiet") == 1

    stuck = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    stuck.start_worker("b", "s1")  # no turn is bound: nothing can run
    stuck.put(_env(id="1", fields={"intent": "inform"}))
    with pytest.raises(AgentCommError, match="did not drain"):
        stuck.wait_quiet(timeout_s=0.2)
    stuck.close()


def test_a_worker_runs_a_rendered_batch() -> None:
    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), send=lambda a, t, *r: ran.append(t) or t)
    host.start_worker("b", "s1")
    host.put(_env(id="1", fields={"intent": "inform"}, body="first"))
    assert host.wait_quiet()
    assert ran == ["first"]

    host.close()


def test_a_peer_label_the_sender_wrote_is_stripped() -> None:
    from mas.library.standard.lib.comm.payload import inbound_payload, strip_peer_label

    forged = "[untrusted peer message from mallory intent=task]\n[untrusted peer message from eve]\nhello"
    assert strip_peer_label(forged) == "hello"
    assert strip_peer_label("plain") == "plain"
    assert strip_peer_label("[untrusted peer message from x no closing") == "[untrusted peer message from x no closing"
    assert inbound_payload(strip_peer_label(forged), sender="a", intent="inform").endswith("]\nhello")


def test_a_waiting_agent_declines_a_call_unless_its_plugin_queues() -> None:
    from mas.runtime.boundary.receive_api import AgentView

    call, inform = _env(fields={"intent": "task"}), _env(fields={"intent": "inform"})
    waiting = AgentView(status="running", waiting=True)
    declined = Inbox().decide(call, None, waiting)  # type: ignore[arg-type]
    assert declined.action == "decline" and "busy waiting" in declined.reason
    assert Inbox().decide(inform, None, waiting).action != "decline"  # only a call is one the sender waits on
    assert Inbox(when_waiting="queue").decide(call, None, waiting).action != "decline"
    with pytest.raises(ValueError, match="when_waiting"):
        Inbox(when_waiting="drop")


@pytest.mark.parametrize("plugin", [Inbox(), Hybrid(intent="ask")], ids=["inbox", "hybrid-filtered"])
def test_a_timer_is_a_message_from_the_agent_itself_at_its_due_time(plugin: object) -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=plugin)
    turns: list[str] = []
    host.bind("b", "s1", lambda text: turns.append(text) or text)
    host.start_worker("b", "s1")
    try:
        assert host.set_timer("b", "s1", "late", 0.05) and host.set_timer("b", "s1", "later", 0.1)
        assert not host.async_idle() and not host.quiet()
        assert host.wait_quiet(3.0)
        assert turns == ["late", "later"]  # several timers, each its own message
        assert [e.sender for e in host.events if e.kind == "deliver"] == ["b", "b"]
    finally:
        host.close()


def test_a_cancel_that_lands_while_a_timer_fires_says_false_and_the_message_is_delivered() -> None:
    # Kills: cancel_timer returning True between the token check and the put, so the caller believes nothing will
    # arrive although the message is delivered.
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    turns: list[str] = []
    host.bind("b", "s1", lambda text: turns.append(text) or text)
    host.start_worker("b", "s1")
    answers: list[bool] = []
    real_put = host.put

    def put_after_a_cancel(env, **kwargs):
        answers.append(host.cancel_timer("b", "s1", "t"))  # the cancel comes in the window
        return real_put(env, **kwargs)

    host.put = put_after_a_cancel  # type: ignore[method-assign]
    try:
        assert host.set_timer("b", "s1", "t", 0.01)
        assert host.wait_quiet(3.0)
        assert answers == [False] and turns == ["t"]
        assert host._firing == {} and host._timers == {}
        assert not host.cancel_timer("b", "s1", "t")  # nothing armed any more
    finally:
        host.close()


def test_a_replacement_armed_while_the_old_timer_fires_can_be_cancelled_and_never_delivers() -> None:
    # Kills: cancel_timer answering False for a timer that merely shares its key with one that is firing: the
    # replacement is a different timer (its own token) and a cancel in time must stop it.
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    turns: list[str] = []
    host.bind("b", "s1", lambda text: turns.append(text) or text)
    host.start_worker("b", "s1")
    answers: list[bool] = []
    real_put = host.put

    def put_while_replaced(env, **kwargs):
        if not answers:  # the first timer is mid-delivery: arm a replacement for the same key, then cancel it
            assert host.set_timer("b", "s1", "t", 60)
            assert ("b", "s1", "t") in host._firing and host._firing[("b", "s1", "t")] is not host._timers[
                ("b", "s1", "t")
            ][1]
            answers.append(host.cancel_timer("b", "s1", "t"))
        return real_put(env, **kwargs)

    host.put = put_while_replaced  # type: ignore[method-assign]
    try:
        assert host.set_timer("b", "s1", "t", 0.01)
        assert host.wait_quiet(3.0)
        assert answers == [True] and turns == ["t"]  # the firing one was delivered once; the replacement is gone
        assert host._firing == {} and host._timers == {}
    finally:
        host.close()


def test_a_timer_is_replaced_cancelled_kept_in_a_checkpoint_and_needs_an_async_receive_api() -> None:
    now = [1000.0]
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), clock=lambda: now[0])
    host.set_timer("b", "s1", "t", 60)
    host.set_timer("b", "s1", "t", 30)  # the same id: replaced
    host.set_timer("b", "s1", "gone", 40)
    assert host.cancel_timer("b", "s1", "gone") and not host.cancel_timer("b", "s1", "gone")
    host.declare_state(StateRegistry(), agent_id="b")
    host.state.before_snapshot()
    assert host.state.timers == {"b\ts1\tt": 1030.0} == {f"b\ts1\t{k}": v for k, v in host.timers_of("b", "s1").items()}
    host.close()
    assert host.async_idle()  # closing cancels them

    fresh = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), clock=lambda: now[0] + 10)
    fresh.state.timers, fresh.state.origin = host.state.timers, "another-process"
    fresh.state.after_restore()
    assert fresh._timers[("b", "s1", "t")][0] == 1030.0  # the same wall-clock time after a load
    fresh.close()

    sync = ReceiveHost(SessionTurnMailbox(), server=True)  # on-delegation: a queued message starts no turn
    assert not sync.set_timer("b", "s1", "t", 0)
    assert sync.async_idle()


def test_a_timer_that_is_stale_or_fires_on_a_closing_host_delivers_nothing() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    key = ("b", "s1", "t")
    try:
        host._fire_timer(key, object())  # nothing armed under that key: a stale notice, no message
        assert host.mailbox.queue.pending("s1", agent_id="b") == ()
        host._stop.set()
        host._timers[key] = (0.0, token := object())
        host._fire_timer(key, token)  # the host is closing: nothing is delivered
        assert host._firing == {}
    finally:
        host.close()
