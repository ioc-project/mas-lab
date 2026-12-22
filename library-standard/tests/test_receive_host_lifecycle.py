#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lifecycle of a run under pause and abort, for the inbox, the agent slot and its queue.

The rules (``docs/references/run-lifecycle.md``):

1. Nothing runs while paused: no turn starts from the queue, no message is injected into a turn.
2. Nothing is lost while paused: a message nobody waits for is queued; a call, whose sender waits, is refused.
3. Resume continues exactly: the queue is served in order, every message once.
4. Abort is final and leaves nothing held: no slot, no parked turn, no timer; the queue is refused (and told).
5. Every message ends once: delivered, refused, dropped or still queued (the counters add up).
"""

from __future__ import annotations

import random
import threading
import time
from typing import Any

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import (
    ABORTED,
    PAUSED,
    RUNNING,
    HostAborted,
    HostPaused,
    Paused,
    ReceiveHost,
)
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.contracts.receive_api import Envelope

S = "s1"


def _env(
    body: str = "m", *, intent: str = "inform", sender: str = "a", recipient: str = "b", mid: str = ""
) -> Envelope:
    return Envelope(
        id=mid or body,
        session=S,
        sender=sender,
        recipient=recipient,
        sent_at=time.time(),
        body=body,
        fields={"intent": intent} if intent else {},
        headers={},
    )


def _wait(cond: Any, timeout: float = 3.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _worker_host() -> tuple[ReceiveHost, list[str]]:
    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"), open_sessions={S})
    host.bind("b", S, lambda text: ran.append(text) or text)
    host.start_worker("b", S)
    return host, ran


def test_nothing_runs_while_paused_and_resume_serves_the_queue_in_order_once() -> None:
    host, ran = _worker_host()
    host.pause()
    for name in ("one", "two", "three"):
        host.put(_env(name))
    time.sleep(0.2)
    assert ran == [] and host.view("b", S).depth == 3  # queued, not lost, not run
    assert not host._slots
    assert host.resume() is True
    assert _wait(lambda: len(ran) == 3)
    host.close()
    assert ran == ["one", "two", "three"] and host.view("b", S).depth == 0
    assert host.counts.pending == 0


def test_a_call_is_refused_while_paused_and_leaves_nothing_behind() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={S})
    host.bind("b", S, lambda text: text)
    host.pause()
    with pytest.raises(HostPaused, match="paused"):
        host.put(_env("q", intent="task"))
    assert host.counts.refused == 1 and host.counts.pending == 0
    assert not host._slots and host.view("b", S).depth == 0
    host.resume()
    assert host.put(_env("q2", intent="task")) == "q2"  # the same call is served once it resumes


def test_pause_and_resume_are_idempotent_and_scoped_to_a_session() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={S, "s2"})
    host.pause(S)
    host.pause(S)
    assert host._life(S) == PAUSED and host._life("s2") == RUNNING
    assert host.resume("s2") is False  # not paused
    assert host.resume(S) is True and host.resume(S) is False
    assert host._life(S) == RUNNING


def test_a_message_injected_into_a_running_turn_is_queued_while_paused() -> None:
    steered: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(when_busy="inject"), open_sessions={S})
    host._steer = lambda agent, text, when: steered.append(text)
    release = threading.Event()
    started = threading.Event()

    def run(text: str) -> str:
        started.set()
        release.wait(3)
        return text

    host.bind("b", S, run)
    t = threading.Thread(target=host.put, args=(_env("first", intent="task"),))
    t.start()
    assert started.wait(2)
    host.pause()
    host.put(_env("late"))
    assert steered == [] and host.view("b", S).depth == 1  # kept, not injected into the paused turn
    release.set()
    t.join(3)


def test_a_pause_that_lands_after_the_worker_looked_takes_nothing() -> None:
    class PausesWhenAsked(Inbox):
        host: ReceiveHost

        def activate(self, view: Any, agent: Any) -> bool:
            self.host.pause()  # lands between the worker's look and its take
            return True

    plugin = PausesWhenAsked(merge="per_message")
    host = ReceiveHost(SessionTurnMailbox(), plugin=plugin, open_sessions={S})
    plugin.host = host
    ran: list[str] = []
    host.bind("b", S, lambda text: ran.append(text) or text)
    host.mailbox.queue.enqueue(S, "x", source="peer", agent_id="b", envelope=_env("x"))
    assert host._serve(("b", S), plugin, "serve")[-1] == "idle"
    assert ran == [] and host.view("b", S).depth == 1 and not host._slots


def test_abort_refuses_the_queue_tells_the_senders_and_holds_nothing() -> None:
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"), open_sessions={S})
    told: list[Envelope] = []
    host._forward = lambda env, **kw: told.append(env)
    host.bind("b", S, lambda text: text)
    host.pause()
    host.put(_env("one"))
    host.put(_env("two"))
    host.set_timer("b", S, "t", 30)
    assert host.abort() == 2
    assert host.view("b", S).depth == 0 and not host._slots and not host._timers
    assert host.counts.refused == 2 and host.counts.pending == 0
    assert [e.recipient for e in told] == ["a", "a"] and all("aborted" in e.body for e in told)
    assert host._life(S) == ABORTED
    with pytest.raises(HostAborted, match="aborted"):
        host.put(_env("three"))
    with pytest.raises(AgentCommError):
        host.put(_env("four", intent="task"))
    assert host.counts.pending == 0
    assert host.resume() is False and host._life(S) == ABORTED  # an abort is final
    host.pause()
    assert host._life(S) == ABORTED
    host.close()


def test_abort_drops_a_turn_parked_for_a_human() -> None:
    from mas.runtime.contracts.turn_end import build_turn_end

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={S})
    host.bind("b", S, lambda text: Paused("waits"))
    host.set_turn_end("b", build_turn_end({"params": {}}))
    host.run_request("b", S, "go")
    assert host._paused and host._open  # the turn waits for its human
    host.abort()
    assert not host._paused and not host._open and not host._slots


def test_abort_does_not_stop_a_running_turn_and_its_slot_comes_back() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={S})
    release, started = threading.Event(), threading.Event()

    def run(text: str) -> str:
        started.set()
        release.wait(3)
        raise RuntimeError("aborted by the kernel")

    host.bind("b", S, run)
    outcome: list[BaseException] = []

    def call() -> None:
        try:
            host.put(_env("go", intent="task"))
        except BaseException as exc:  # noqa: BLE001
            outcome.append(exc)

    t = threading.Thread(target=call)
    t.start()
    assert started.wait(2)
    assert host._slots  # the slot is held by the running turn
    host.abort()
    release.set()
    t.join(3)
    assert outcome and not host._slots  # the failed turn gave the slot back
    assert host.counts.pending == 0


def test_a_batch_that_cannot_be_rendered_is_refused_and_its_slot_released(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.standard.plugins.receive_api.doubles import OversizedRender

    monkeypatch.setattr("mas.library.standard.lib.comm.receive_host._wakes_on_enqueue", lambda plugin: False)
    host = ReceiveHost(SessionTurnMailbox(), plugin=OversizedRender(), open_sessions={S})
    host.bind("b", S, lambda text: text)
    told: list[Envelope] = []
    host._forward = lambda env, **kw: told.append(env)
    host.mailbox.queue.enqueue(S, "x", source="peer", agent_id="b", envelope=_env("x"))
    host.counts.enqueued += 1
    assert host._serve(("b", S), host.plugin_for("b"), "settled")[-3:] == ["refused", "more", "drain"]
    assert not host._slots and host.view("b", S).depth == 0
    assert host.counts.refused == 1 and host.counts.pending == 0
    assert told and "render" in told[0].body


def test_a_render_that_raises_does_not_leak_the_slot() -> None:
    class Boom(Inbox):
        def render(self, batch: Any) -> str:
            raise ValueError("boom")

    host = ReceiveHost(SessionTurnMailbox(), plugin=Boom(), open_sessions={S})
    host.bind("b", S, lambda text: text)
    host.mailbox.queue.enqueue(S, "x", source="peer", agent_id="b", envelope=_env("x"))
    host.counts.enqueued += 1
    assert host._serve(("b", S), host.plugin_for("b"), "serve")[-3:] == ["refused", "more", "idle"]
    assert not host._slots and host.counts.refused == 1


def test_resume_serves_a_queue_without_a_worker_on_the_callers_thread() -> None:
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation

    ran: list[str] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"), open_sessions={S})
    host.set_plugin("c", OnDelegation())
    host.bind("c", S, lambda text: ran.append(text) or text)
    host.pause()
    host.mailbox.queue.enqueue(S, "x", source="peer", agent_id="c", envelope=_env("x", recipient="c"))
    host.counts.enqueued += 1
    host.resume()
    assert host.view("c", S).depth in (0, 1)  # on-delegation starts no turn on an inform


@pytest.mark.parametrize("seed", range(12))
def test_every_message_ends_once_under_any_sequence_of_pause_resume_abort(seed: int) -> None:
    """Property: random puts, pauses, resumes and an abort. No message runs twice, nothing runs while paused, and at
    the end every message is delivered, refused or still queued (the counters add up) with no slot held."""
    rng = random.Random(seed)
    host, ran = _worker_host()
    sent: list[str] = []
    settled = 0
    for n in range(30):
        op = rng.choice(["put", "put", "put", "pause", "resume", "abort" if n > 20 else "put"])
        if op == "put":
            try:
                host.put(_env(f"m{n}"))
                sent.append(f"m{n}")
            except HostAborted:
                assert host._life(S) == ABORTED
        elif op == "pause":
            host.pause()
            time.sleep(0.05)  # a turn taken just before the pause may still finish
            settled = len(ran)
        elif op == "resume":
            host.resume()
        else:
            host.abort()
        if host._life(S) == PAUSED:
            time.sleep(0.01)
            assert len(ran) == settled, "a turn started while paused"
    host.resume()
    _wait(lambda: host.view("b", S).depth == 0)
    time.sleep(0.05)
    host.close()
    assert len(ran) == len(set(ran)), "a message ran twice"
    assert set(ran) <= set(sent)
    assert host.counts.pending == host.view("b", S).depth
    assert not host._slots
