#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Host checks I3 (session) and I4 (link-set identity) before any plugin runs."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost, SessionRefused, admit_envelope, check_session
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, inbound_send
from mas.runtime.boundary.receive_api import Envelope


def _env(**overrides: object) -> Envelope:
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
    values.update(overrides)
    return Envelope(**values)  # type: ignore[arg-type]


def test_a_foreign_session_is_refused() -> None:
    env = _env(session="s-other")
    with pytest.raises(SessionRefused, match="s-other"):
        check_session(env, open_sessions={"s1"})


def test_an_open_session_is_accepted() -> None:
    check_session(_env(), open_sessions={"s1", "s2"})


def test_a_server_may_open_a_new_session() -> None:
    check_session(_env(session="new"), open_sessions={"s1"}, server=True)


def test_link_set_fields_win_and_caller_names_are_dropped() -> None:
    env = _env(fields={"sender": "evil", "session": "forged", "intent": "task", "x.ring.token": "t"})
    checked = admit_envelope(
        env,
        sender="a",
        recipient="b",
        session="s1",
        open_sessions={"s1"},
    )
    assert checked.envelope.sender == "a"
    assert checked.envelope.session == "s1"
    assert "sender" in checked.ignored_fields
    assert "session" in checked.ignored_fields
    assert checked.envelope.fields == {"intent": "task", "x.ring.token": "t"}


def test_admit_rewrites_a_forged_sender_attribute() -> None:
    env = _env(sender="evil", session="s-forged")
    checked = admit_envelope(
        env,
        sender="a",
        recipient="b",
        session="s1",
        open_sessions={"s1"},
    )
    assert checked.envelope.sender == "a"
    assert checked.envelope.session == "s1"


def test_two_sessions_do_not_cross() -> None:
    incoming = _env(session="s1")
    with pytest.raises(SessionRefused):
        admit_envelope(
            incoming,
            sender="a",
            recipient="b",
            session="s1",
            open_sessions={"s2"},
        )


def test_two_agents_in_one_session_have_separate_queues() -> None:
    mailbox = SessionTurnMailbox()
    host = ReceiveHost(mailbox)
    seen: list[str] = []
    host.bind("backend", "s1", lambda text: seen.append(f"backend:{text}") or text)
    host.bind("db", "s1", lambda text: seen.append(f"db:{text}") or text)
    assert host.put(_env(recipient="backend", body="one", session="s1")) == "one"
    assert host.put(_env(recipient="db", body="two", session="s1")) == "two"
    assert seen == ["backend:one", "db:two"]
    assert mailbox.queue.peek("s1", agent_id="backend") == []
    assert mailbox.queue.peek("s1", agent_id="db") == []


def test_a_second_put_waits_instead_of_busy() -> None:
    mailbox = SessionTurnMailbox()
    host = ReceiveHost(mailbox)
    busy = threading.Event()
    release = threading.Event()
    seen: list[str] = []
    inflight = threading.Lock()

    def run(text: str) -> str:
        if not inflight.acquire(blocking=False):
            raise AssertionError("two turns of one agent overlapped")
        try:
            seen.append(text)
            if text == "first":
                busy.set()
                assert release.wait(2)
            return f"ok:{text}"
        finally:
            inflight.release()

    host.bind("backend", "s1", run)

    def first() -> str:
        return host.put(_env(id="f1", recipient="backend", body="first", session="s1"))

    def second() -> str:
        assert busy.wait(2)
        return host.put(_env(id="f2", recipient="backend", body="second", session="s1"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        b = pool.submit(second)
        assert busy.wait(2)
        release.set()
        assert {a.result(timeout=3), b.result(timeout=3)} == {"ok:first", "ok:second"}
    assert seen == ["first", "second"]


def test_put_refuses_a_session_that_is_not_open() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("backend", "s1", lambda text: text)
    with pytest.raises(SessionRefused):
        host.put(_env(recipient="backend", body="x", session="s-other"))


def test_put_needs_a_bound_agent() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("backend", "s1", lambda text: text)
    with pytest.raises(AgentCommError, match="no inbox"):
        host.put(_env(recipient="db", body="x", session="s1"))


def test_put_binds_inbound_send_from_the_envelope() -> None:
    mailbox = SessionTurnMailbox()
    host = ReceiveHost(mailbox)
    seen: list[object] = []

    def run(text: str) -> str:
        seen.append(inbound_send())
        return text

    host.bind("backend", "s1", run)
    host.put(_env(id="m9", recipient="backend", sender="sre", body="hi", session="s1"))
    record = seen[0]
    assert record is not None
    assert record.sender == "sre"
    assert record.session == "s1"
    assert record.id == "m9"


def test_local_link_delivers_through_the_host() -> None:
    mailbox = SessionTurnMailbox()
    host = ReceiveHost(mailbox)
    host.bind("worker", "s1", lambda text: f"ok:{text}")
    comm = LocalAgentComm(lambda *_: "unused", agent_id="mod", session="s1", inbox_of=lambda _agent: host)
    assert asyncio.run(comm.asend("worker", "hi")) == "ok:hi"


def test_conservation_counts_every_put() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    host.put(_env(recipient="b", body="one"))
    from mas.library.standard.plugins.receive_api.doubles import Lossy

    host.set_plugin("b", Lossy())
    assert host.put(_env(id="2", recipient="b", body="drop")) == "dropped"
    with pytest.raises(AgentCommError):
        host.put(_env(id="3", recipient="missing", session="s1", body="x"))
    c = host.counts
    assert c.enqueued == c.delivered + c.dropped + c.refused + c.pending


def test_busy_returns_peer_busy() -> None:
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
    from mas.runtime.boundary.agentcomm.protocol import PeerBusy

    busy = threading.Event()
    release = threading.Event()

    def run(text: str) -> str:
        if text == "first":
            busy.set()
            assert release.wait(2)
        return text

    host = ReceiveHost(SessionTurnMailbox(), plugin=OnDelegation(when_busy="busy"))
    host.bind("b", "s1", run)

    def first() -> str:
        return host.put(_env(recipient="b", body="first"))

    def second() -> str:
        return host.put(_env(id="2", recipient="b", body="late"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        assert busy.wait(2)
        b = pool.submit(second)
        with pytest.raises(PeerBusy):
            b.result(timeout=3)
        release.set()
        assert a.result(timeout=3) == "first"


def test_a_call_into_an_agent_that_waits_fails_at_once() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    started = threading.Event()
    release = threading.Event()

    def run_b(text: str) -> str:
        started.set()
        assert release.wait(2)
        return text

    host.bind("b", "s1", run_b)
    host.bind("a", "s1", lambda text: host.put(_env(id="2", sender="b", recipient="a", body=text)))

    def first() -> str:
        with host.waiting_on_call("a", "s1"):  # the sender marks itself before it sends
            return host.put(_env(recipient="b", sender="a", body="go", fields={"intent": "task"}))

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(first)
        assert started.wait(2)
        with pytest.raises(AgentCommError, match="busy waiting"):
            host.put(_env(id="3", sender="b", recipient="a", body="back", fields={"intent": "task"}))
        release.set()
        assert pending.result(timeout=3) == "go"


def test_forging_plugin_cannot_change_sender() -> None:
    from mas.library.standard.plugins.receive_api.doubles import Forging

    seen: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Forging())
    host.bind("b", "s1", lambda text: seen.append(inbound_send().sender) or text)
    host.put(_env(recipient="b", sender="a", body="hi"))
    assert seen == ["a"]


def test_oversized_render_is_refused() -> None:
    from mas.library.standard.plugins.receive_api.doubles import OversizedRender

    host = ReceiveHost(SessionTurnMailbox(), plugin=OversizedRender())
    host.bind("b", "s1", lambda text: text)
    with pytest.raises(AgentCommError, match="render exceeds max size"):
        host.put(_env(recipient="b", body="x"))
    assert host.counts.refused >= 1


def test_restore_keeps_a_queued_item_once() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True)
    host.bind("b", "s1", lambda text: text)
    host.put(_env(recipient="b", body="held", fields={"intent": "publish"}))
    rows = host.snapshot("s1", "b")
    assert len(rows) == 1
    other = ReceiveHost(SessionTurnMailbox(), server=True)
    other.restore("s1", "b", rows)
    again = other.snapshot("s1", "b")
    assert [row["body"] for row in again] == ["held"]
    other.restore("s1", "b", rows)
    assert [row["body"] for row in other.snapshot("s1", "b")] == ["held"]


def test_tool_plugin_never_starts_a_turn() -> None:
    from mas.library.standard.plugins.receive_api.tool import Tool

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Tool())
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    assert host.put(_env(recipient="b", body="wait"))
    assert ran == []
    assert host.view("b", "s1").depth == 1


def test_inbox_plugin_wakes_one_turn_per_message() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"))
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    host.start_worker("b", "s1")
    host.put(_env(recipient="b", body="one", fields={"intent": "inform"}))
    deadline = time.time() + 2
    while not ran and time.time() < deadline:
        time.sleep(0.02)
    host.close()
    assert ran == ["one"]


def test_inbox_queues_inform_while_busy_even_when_when_busy_is_busy() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox
    from mas.runtime.boundary.agentcomm.protocol import PeerBusy

    busy = threading.Event()
    release = threading.Event()

    def run(text: str) -> str:
        if text == "first":
            busy.set()
            assert release.wait(2)
        return text

    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(when_busy="busy"))
    host.bind("b", "s1", run)

    def first() -> str:
        return host.put(_env(recipient="b", body="first", fields={"intent": "task"}))

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(first)
        assert busy.wait(2)
        assert host.put(_env(id="2", recipient="b", body="note", fields={"intent": "inform"}))
        assert host.view("b", "s1").depth == 1
        with pytest.raises(PeerBusy):
            host.put(_env(id="3", recipient="b", body="late", fields={"intent": "task"}))
        release.set()
        assert pending.result(timeout=3) == "first"
    host.close()


def test_quiet_when_empty() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    assert host.quiet()
    host.put(_env(recipient="b", body="x"))
    assert host.quiet()


def test_i2_holds_after_lossy_and_queue() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    for i in range(3):
        host.put(_env(id=str(i), recipient="b", body=str(i)))
    c = host.counts
    assert c.enqueued == c.delivered + c.dropped + c.refused + c.pending
    assert host.events


def test_idle_inform_runs_a_turn_on_on_delegation() -> None:
    seen: list[str] = []
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: seen.append(text) or text)
    assert host.put(_env(id="i1", recipient="b", body="note", fields={"intent": "inform"})) == "note"
    assert seen == ["note"]


def test_queued_inform_is_concatenated_onto_the_next_task() -> None:
    seen: list[str] = []
    started = threading.Event()
    release = threading.Event()
    host = ReceiveHost(SessionTurnMailbox())

    def run(text: str) -> str:
        seen.append(text)
        if text == "first":
            started.set()
            assert release.wait(2)
        return text

    host.bind("b", "s1", run)

    def first() -> str:
        return host.put(_env(recipient="b", body="first"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(first)
        assert started.wait(2)
        host.put(_env(id="i1", recipient="b", body="note", fields={"intent": "inform"}))
        release.set()
        assert pending.result(timeout=3) == "first"
    assert host.put(_env(id="t1", recipient="b", body="go")) == "note\ngo"
    assert seen == ["first", "note\ngo"]
    assert host.view("b", "s1").depth == 0


def test_two_session_inboxes_do_not_mix() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True)
    host.bind("b", "s1", lambda text: text)
    host.bind("b", "s2", lambda text: text)
    host.put(_env(recipient="b", session="s1", body="one", fields={"intent": "publish"}))
    assert host.view("b", "s1").depth == 1
    assert host.view("b", "s2").depth == 0


def test_batch_window_takes_messages_that_arrived_together() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(batch_window_s=10, merge="concat"))
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    now = time.time()
    for i in range(5):
        host.put(_env(id=str(i), recipient="b", body=str(i), sent_at=now, fields={"intent": "inform"}))
    host.start_worker("b", "s1")
    deadline = time.time() + 2
    while len(ran) < 1 and time.time() < deadline:
        time.sleep(0.02)
    host.close()
    assert ran == ["0\n1\n2\n3\n4"]


def test_hybrid_wakes_only_on_a_matching_field() -> None:
    from mas.library.standard.plugins.receive_api.hybrid import Hybrid

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Hybrid(field="x.ring.token"))
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    host.start_worker("b", "s1")
    host.put(_env(id="1", recipient="b", body="skip", fields={"intent": "inform"}))
    time.sleep(0.15)
    assert ran == []
    host.put(_env(id="2", recipient="b", body="token", fields={"intent": "inform", "x.ring.token": "1"}))
    deadline = time.time() + 2
    while not ran and time.time() < deadline:
        time.sleep(0.02)
    host.close()
    assert ran[-1].endswith("token")
    assert "skip" not in ran[-1]


def test_inform_during_a_turn_does_not_start_a_second_turn() -> None:
    peak = [0]
    n = 0
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()

    def run(text: str) -> str:
        nonlocal n
        with lock:
            n += 1
            peak[0] = max(peak[0], n)
        if text == "first":
            started.set()
            assert release.wait(2)
        with lock:
            n -= 1
        return text

    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", run)

    def first() -> str:
        return host.put(_env(recipient="b", body="first"))

    def second() -> str:
        assert started.wait(2)
        host.put(_env(id="i1", recipient="b", body="note", fields={"intent": "inform"}))
        return host.put(_env(id="t1", recipient="b", body="go"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        b = pool.submit(second)
        assert started.wait(2)
        release.set()
        a.result(timeout=3)
        b.result(timeout=3)
    assert peak[0] == 1


def test_wait_quiet_does_not_wait_for_on_delegation_inform() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    host.put(_env(recipient="b", body="held", fields={"intent": "publish"}))
    assert host.wait_quiet() is True
    assert host.view("b", "s1").depth == 1
    assert not any(event.kind == "run.quiet" for event in host.events)


def test_wait_quiet_drains_inbox_then_emits_run_quiet() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"))
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    host.start_worker("b", "s1")
    host.put(_env(recipient="b", body="one", fields={"intent": "inform"}))
    assert host.wait_quiet() is True
    host.close()
    assert ran == ["one"]
    assert host.events[-1].kind == "run.quiet"


def test_local_link_without_a_host_still_serializes() -> None:
    peak = [0]
    n = 0
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()

    def run(*_args: object) -> str:
        nonlocal n
        with lock:
            n += 1
            peak[0] = max(peak[0], n)
        started.set()
        assert release.wait(2)
        with lock:
            n -= 1
        return "ok"

    comm = LocalAgentComm(run, agent_id="mod")

    def first() -> str:
        return asyncio.run(comm.asend("w", "first"))

    def second() -> str:
        assert started.wait(2)
        return asyncio.run(comm.asend("w", "second"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        b = pool.submit(second)
        assert started.wait(2)
        release.set()
        assert a.result(timeout=3) == "ok"
        assert b.result(timeout=3) == "ok"
    assert peak[0] == 1


def test_never_activates_does_not_wake() -> None:
    from mas.library.standard.plugins.receive_api.doubles import NeverActivates

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=NeverActivates())
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    host.start_worker("b", "s1")
    host.put(_env(recipient="b", body="held", fields={"intent": "inform"}))
    time.sleep(0.15)
    host.close()
    assert ran == []
    assert host.view("b", "s1").depth == 1


def test_a_failed_turn_does_not_kill_the_worker() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    ran: list[str] = []

    def turn(text: str) -> str:
        ran.append(text)
        if text == "boom":
            raise RuntimeError("turn failed")
        return text

    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox())
    host.bind("b", "s1", turn)
    host.start_worker("b", "s1")
    for i, body in enumerate(["boom", "after"]):
        host.put(_env(id=str(i), sender="user", body=body, fields={"intent": "inform"}))
        deadline = time.time() + 2
        while len(ran) <= i and time.time() < deadline:
            time.sleep(0.02)
    host.close()
    assert ran == ["boom", "after"]
    assert host.counts.refused == 1 and host.counts.delivered == 1 and host.counts.pending == 0


def test_a_failed_turn_ends_the_turn_and_leaves_the_slot_idle() -> None:
    """The host coupling wires the scheduler's ``error`` to the end of a turn: on the real host a turn that raises
    leaves the activation slot idle (no slot is kept), so the next message begins a turn."""
    from mas.library.standard.lib.comm.activation import IDLE
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    seen: list[str] = []

    def turn(text: str) -> str:
        seen.append(text)
        if text == "boom":
            raise RuntimeError("turn failed")
        return text

    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox())
    host.bind("b", "s1", turn)
    host.start_worker("b", "s1")
    host.put(_env(id="0", sender="user", body="boom", fields={"intent": "inform"}))
    deadline = time.time() + 2
    while not seen and time.time() < deadline:
        time.sleep(0.02)
    while host.counts.refused < 1 and time.time() < deadline:
        time.sleep(0.02)
    host.close()
    assert seen == ["boom"] and host.counts.refused == 1
    assert host._state(("b", "s1", "")) == IDLE and host._slots == {}


def test_an_idle_worker_does_not_poll() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    class Counting(Inbox):
        looks = 0

        def activate(self, view, agent):  # type: ignore[no-untyped-def]
            type(self).looks += 1
            return super().activate(view, agent)

    host = ReceiveHost(SessionTurnMailbox(), plugin=Counting())
    host.bind("b", "s1", lambda text: text)
    host.start_worker("b", "s1")
    time.sleep(0.7)
    host.close()
    assert Counting.looks <= 1


def test_two_agents_calling_each_other_at_once_do_not_wait_for_ever() -> None:
    """Each agent owns a host. Two agents that call each other at once must not wait on each other for ever."""
    hosts = {name: ReceiveHost(SessionTurnMailbox()) for name in ("a", "b")}
    inside = {name: threading.Event() for name in hosts}
    refused: list[str] = []

    def turn(me: str, other: str):
        def run(text: str) -> str:
            inside[me].set()
            assert inside[other].wait(2)  # both turns are running before either calls the other
            try:
                with hosts[me].waiting_on_call(me, "s1"):  # each sender marks its own host only
                    return hosts[other].put(_env(id=f"{me}1", sender=me, recipient=other, fields={"intent": "task"}))
            except AgentCommError as exc:
                refused.append(f"{me}: {exc}")
                return "refused"

        return run

    for name, other in (("a", "b"), ("b", "a")):
        hosts[name].bind(name, "s1", turn(name, other))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(hosts["a"].put, _env(id="u1", sender="user", recipient="a", fields={"intent": "task"}))
        second = pool.submit(hosts["b"].put, _env(id="u2", sender="user", recipient="b", fields={"intent": "task"}))
        first.result(timeout=5)
        second.result(timeout=5)
    assert refused and all("busy waiting" in item for item in refused)


def test_the_wait_mark_counts_calls_and_ends_with_them() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    with host.waiting_on_call("a", "s1"):
        with host.waiting_on_call("a", "s1"):
            pass
        assert host._slots[("a", "s1", "")].open == 1  # noqa: SLF001
    assert host._slots == {}  # noqa: SLF001
    with pytest.raises(RuntimeError), host.waiting_on_call("a", "s1"):
        raise RuntimeError("the call failed")
    assert host._slots == {}  # noqa: SLF001


def test_a_chain_and_a_fan_out_are_still_allowed() -> None:
    """Only an agent that waits refuses a call: a callee that does not wait takes it, whoever else is called."""
    hosts = {name: ReceiveHost(SessionTurnMailbox()) for name in ("a", "b", "c")}
    for name in hosts:
        hosts[name].bind(name, "s1", lambda text, name=name: f"{name}:{text}")
    with hosts["a"].waiting_on_call("a", "s1"):
        assert hosts["b"].put(_env(id="1", sender="a", recipient="b", fields={"intent": "task"})) == "b:hi"
        assert hosts["c"].put(_env(id="2", sender="a", recipient="c", fields={"intent": "task"})) == "c:hi"
    assert hosts["a"].put(_env(id="3", sender="c", recipient="a", fields={"intent": "task"})) == "a:hi"


def test_a_put_with_no_bound_agent_keeps_the_counts_balanced() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    with pytest.raises(AgentCommError):
        host.put(_env())
    assert host.counts.pending == 0 and host.counts.refused == 1


def test_two_holds_on_one_agent_stay_busy_until_both_leave() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    key = ("b", "s1")
    host._enter(key)
    host._enter(key)
    host._leave(key)
    assert (*key, "") in host._slots
    host._leave(key)
    assert (*key, "") not in host._slots


def test_the_event_log_is_bounded() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("b", "s1", lambda text: text)
    assert host.events.maxlen


def test_inject_without_a_steer_path_keeps_the_message() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"}, plugin=Inbox(when_busy="inject"))
    host.bind("b", "s1", lambda text: text)
    host.put(_env(fields={"intent": "inform"}))
    assert host.counts.dropped == 0 and host.counts.pending == 1
    assert [item.envelope.id for item in host.mailbox.queue.pending("s1", agent_id="b")] == ["1"]


def test_a_foreign_session_is_refused_by_a_bound_host() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"}, server=False)
    host.bind("b", "s1", lambda text: text)
    with pytest.raises(SessionRefused):
        host.put(_env(session="s-other"))


def test_a_resent_async_message_is_delivered_once() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("b", "s1", lambda text: text)
    first = host.put(_env(id="m1", fields={"intent": "inform"}))
    assert host.put(_env(id="m1", fields={"intent": "inform"})) == first
    assert host.counts.enqueued == 1


def test_a_resent_call_gets_the_first_reply_and_runs_no_second_turn() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    runs: list[str] = []
    host.bind("b", "s1", lambda text: runs.append(text) or f"ran {len(runs)}")
    assert host.put(_env(id="c1", fields={"intent": "task"})) == "ran 1"
    assert host.put(_env(id="c1", fields={"intent": "task"})) == "ran 1"
    assert len(runs) == 1


def test_quiet_across_needs_every_sent_message_to_have_arrived() -> None:
    from mas.library.standard.lib.comm.receive_host import quiet_across

    a = ReceiveHost(SessionTurnMailbox())
    b = ReceiveHost(SessionTurnMailbox())
    a.note_sent()
    assert not quiet_across([a.stats(), b.stats()])  # on the wire
    b.note_received()
    assert quiet_across([a.stats(), b.stats()])


def test_a_resend_while_the_first_runs_waits_for_it_and_shares_its_reply() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    started = threading.Event()
    release = threading.Event()
    runs: list[str] = []

    def run(text: str) -> str:
        runs.append(text)
        started.set()
        assert release.wait(2)
        return "once"

    host.bind("b", "s1", run)
    call = _env(id="c1", fields={"intent": "task"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(host.put, call)
        assert started.wait(2)
        again = pool.submit(host.put, call)
        time.sleep(0.05)
        assert not again.done()  # it waits for the first, it does not start a turn of its own
        release.set()
        assert first.result(timeout=3) == again.result(timeout=3) == "once"
    assert len(runs) == 1


def test_a_failed_message_is_forgotten_so_its_retry_runs() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    attempts: list[str] = []

    def run(text: str) -> str:
        attempts.append(text)
        if len(attempts) == 1:
            raise RuntimeError("first attempt fails")
        return "ok"

    host.bind("b", "s1", run)
    call = _env(id="c2", fields={"intent": "task"})
    with pytest.raises(RuntimeError):
        host.put(call)
    assert host.put(call) == "ok"
    assert len(attempts) == 2


def test_messages_without_an_id_are_never_treated_as_resends() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    runs: list[str] = []
    host.bind("b", "s1", lambda text: runs.append(text) or "ok")
    host.put(_env(id="", fields={"intent": "task"}))
    host.put(_env(id="", fields={"intent": "task"}))
    assert len(runs) == 2


def test_a_failed_queued_turn_is_reported_to_its_sending_agent() -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    told: list[Envelope] = []

    def boom(text: str) -> str:
        raise RuntimeError("boom")

    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(), forward=lambda env, **_: told.append(env))
    host.bind("b", "s1", boom)
    host.start_worker("b", "s1")
    host.put(_env(sender="a", recipient="b", body="go", fields={"intent": "publish"}))
    deadline = time.time() + 2
    while not told and time.time() < deadline:
        time.sleep(0.02)
    host.close()
    assert [(e.recipient, e.sender, e.intent) for e in told] == [("a", "b", "inform")]
    assert told[0].body.startswith("[failed] b could not handle your message 1: boom")
    # the user has no inbox to tell, and a failed notice is not answered with another
    host._tell_failed(_env(sender="user", recipient="b"), RuntimeError("x"))
    host._tell_failed(replace_headers(told[0]), RuntimeError("x"))
    assert len(told) == 1


def replace_headers(env: Envelope) -> Envelope:
    from dataclasses import replace

    return replace(env, sender="a", recipient="b")


def test_host_decisions_are_transport_events_when_observability_is_on() -> None:
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
    from mas.runtime.transport import emit
    from mas.runtime.transport.config import ProtocolTransportConfig, TransportObservabilityConfig

    seen: list[object] = []

    class _Sink:
        def emit(self, event: object) -> None:
            seen.append(event)

    emit.reset()
    emit.bind_config(TransportObservabilityConfig(present=True, defaults=ProtocolTransportConfig()))
    sink = _Sink()
    emit.bind_sink(sink)  # type: ignore[arg-type]
    try:
        host = ReceiveHost(SessionTurnMailbox(), plugin=OnDelegation())
        host.bind("b", "s1", lambda text: text)
        host.put(_env(recipient="b", fields={"intent": "task"}))
    finally:
        emit.reset()
    kinds = [(e.kind, e.protocol, e.attributes["source"], e.attributes["target"]) for e in seen]  # type: ignore[attr-defined]
    assert ("transport.message.sent", "local", "a", "b") in kinds
    assert any(k[0] == "transport.message.completed" for k in kinds)


def _failing_inbox_host(runs: list[str], fail_first: bool) -> tuple[ReceiveHost, list[Envelope]]:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    told: list[Envelope] = []

    def run(text: str) -> str:
        runs.append(text)
        if fail_first and len(runs) == 1:
            raise RuntimeError("boom")
        if not fail_first:
            raise RuntimeError("boom")
        return "ok"

    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(), forward=lambda env, **_: told.append(env))
    host.bind("b", "s1", run)
    host.start_worker("b", "s1")
    return host, told


def _wait_runs(runs: list[str], n: int) -> None:
    deadline = time.time() + 2
    while len(runs) < n and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)


def test_a_failed_inbox_turn_nobody_recovered_fails_the_run() -> None:
    from mas.library.standard.lib.comm.receive_host import AgentCommError

    runs: list[str] = []
    host, _ = _failing_inbox_host(runs, fail_first=False)
    host.put(_env(sender="a", recipient="b", body="go", fields={"intent": "publish"}))
    _wait_runs(runs, 1)
    with pytest.raises(AgentCommError, match="inbox turn of b failed and was not recovered: boom"):
        host.wait_quiet()
    host.close()


def test_a_failed_inbox_turn_followed_by_a_good_one_does_not_fail_the_run() -> None:
    runs: list[str] = []
    host, _ = _failing_inbox_host(runs, fail_first=True)
    host.put(_env(id="m1", sender="a", recipient="b", body="go", fields={"intent": "publish"}))
    _wait_runs(runs, 1)
    host.put(_env(id="m2", sender="a", recipient="b", body="again", fields={"intent": "publish"}))
    _wait_runs(runs, 2)
    assert host.wait_quiet() is True
    host.close()


def test_two_contexts_of_one_agent_run_side_by_side() -> None:
    """An agent runs one turn per context id: two contexts need no turn of the other to end first."""
    host = ReceiveHost(SessionTurnMailbox())
    both = threading.Barrier(2, timeout=3)
    host.bind("b", "s1", lambda text: (both.wait(), text)[1])
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(host.put, _env(id="1", recipient="b", body="one"), context_id="ctx-1")
        second = pool.submit(host.put, _env(id="2", recipient="b", body="two"), context_id="ctx-2")
        assert (first.result(timeout=5), second.result(timeout=5)) == ("one", "two")


def test_a_second_message_in_the_same_context_waits_for_the_first() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    running = 0
    most = 0
    guard = threading.Lock()

    def run(text: str) -> str:
        nonlocal running, most
        with guard:
            running += 1
            most = max(most, running)
        time.sleep(0.15)
        with guard:
            running -= 1
        return text

    host.bind("b", "s1", run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(host.put, _env(id=str(n), sender=f"s{n}", recipient="b", body=str(n)), context_id="ctx-1")
            for n in range(2)
        ]
        assert sorted(f.result(timeout=5) for f in futures) == ["0", "1"]
    assert most == 1


def test_a_delegation_that_comes_back_to_its_starter_runs_in_a_new_context() -> None:
    """a delegates to b and waits; b delegates back to a. The call lands in another context of a, so it runs."""
    hosts = {name: ReceiveHost(SessionTurnMailbox()) for name in ("a", "b")}

    def run_a(text: str) -> str:
        if text == "go":
            with hosts["a"].waiting_on_call("a", "s1", ""):
                return hosts["b"].put(_env(id="1", sender="a", recipient="b", body="work"), context_id="ctx-ab")
        return f"a answers {text}"

    def run_b(text: str) -> str:
        with hosts["b"].waiting_on_call("b", "s1", "ctx-ab"):
            return hosts["a"].put(
                _env(id="2", sender="b", recipient="a", body="question", fields={"intent": "task"}),
                context_id="ctx-ba",
            )

    hosts["a"].bind("a", "s1", run_a)
    hosts["b"].bind("b", "s1", run_b)
    assert hosts["a"].put(_env(id="u", sender="user", recipient="a", body="go", fields={"intent": "task"})) == (
        "a answers question"
    )


def test_a_call_back_into_the_waiting_context_is_declined() -> None:
    host = ReceiveHost(SessionTurnMailbox())
    host.bind("a", "s1", lambda text: text)
    with host.waiting_on_call("a", "s1", "ctx-1"):
        with pytest.raises(AgentCommError, match="busy waiting"):
            host.put(_env(id="1", sender="b", recipient="a", fields={"intent": "task"}), context_id="ctx-1")
        # another context of the same agent is not the one that waits
        assert host.put(_env(id="2", sender="b", recipient="a", fields={"intent": "task"}), context_id="ctx-2") == "hi"


def test_a_message_taken_by_a_worker_is_never_in_neither_the_queue_nor_a_turn() -> None:
    """``async_idle`` is what a run waits on before it closes: a message must leave the queue and enter its turn in one
    step, else a run that looks at that moment ends with the turn still to run."""
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    ran: list[str] = []
    seen: list[bool] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"))
    host.bind("b", "s1", lambda text: ran.append(text) or text)
    original = host._event

    def event(kind: str, env: Envelope) -> None:
        if kind == "take":  # the message is out of the queue: its turn must already count
            seen.append(host.async_idle())
        original(kind, env)

    host._event = event  # type: ignore[method-assign]
    host.start_worker("b", "s1")
    host.put(_env(recipient="b", body="go", fields={"intent": "inform"}))
    assert host.wait_quiet()
    host.close()
    assert ran and seen == [False]
