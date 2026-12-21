# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The inbox host asks ``host_flow`` for its timers and for what follows the end of a turn."""

from __future__ import annotations

import itertools
import time
from typing import Any

import pytest
from mas.library.standard.lib.comm.host_rules import flow
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
from mas.runtime.contracts.receive_api import Envelope
from mas.runtime.machines import spec

S = "s1"


def _env(body: str, recipient: str = "b") -> Envelope:
    return Envelope(
        id=body, session=S, sender="a", recipient=recipient, sent_at=time.time(), body=body,
        fields={"intent": "inform"}, headers={},
    )  # fmt: skip


@pytest.mark.parametrize(
    ("event", "timer", "queued", "active"),
    list(itertools.product(("arm", "cancel", "fire", "stale", "msg", "end"), (False, True), (0, 1, 3), (False, True))),
)
def test_flow_is_one_step_of_the_table_from_what_the_host_has(event, timer, queued, active):
    machine = spec.load("host_flow")
    state = ("armed" if timer else "off", queued, "active" if active else "idle")
    nxt, out, _ = machine.run(state, event)
    assert flow(event, timer=timer, queued=queued, active=active) == (nxt[0] == "armed", out)


def _host(plugin: Any) -> tuple[ReceiveHost, list[str], list[tuple[str, str]]]:
    ran: list[str] = []
    woken: list[tuple[str, str]] = []
    host = ReceiveHost(SessionTurnMailbox(), plugin=plugin, open_sessions={S})
    host.bind("b", S, lambda text: ran.append(text) or text)
    host._wake = lambda agent, session: woken.append((agent, session))  # type: ignore[method-assign]
    return host, ran, woken


def _queue(host: ReceiveHost, *bodies: str) -> None:
    for body in bodies:
        host.mailbox.queue.enqueue(S, body, source="peer", agent_id="b", envelope=_env(body))
        host.counts.enqueued += 1


def test_the_facts_the_host_gives_the_table_are_its_queue_slots_and_timers():
    host, _ran, _woken = _host(OnDelegation())
    assert host._flow_facts("b", S) == (0, False)
    _queue(host, "x", "y")
    host._enter(("b", S), "ctx")
    assert host._flow_facts("b", S) == (2, True)
    assert host._flow_facts("c", S) == (0, False)
    assert host._ends(("b", S)) is True
    host._leave(("b", S), "ctx")
    host.close()


def test_a_turn_that_ends_with_nothing_waiting_drains_and_wakes_nobody():
    host, ran, woken = _host(Inbox(merge="per_message"))
    assert host._serve(("b", S), host.plugin_for("b"), "settled") == ["settle", "drain"]
    assert not ran and not woken
    host.close()


def test_a_turn_that_ends_with_messages_waiting_wakes_the_worker_or_serves_them_here():
    host, ran, woken = _host(Inbox(merge="per_message"))
    _queue(host, "x")
    host._serve_waiting(("b", S))
    assert woken == [("b", S)]  # the plugin has a worker: it is woken, nothing runs on this thread
    host.close()

    host, ran, woken = _host(OnDelegation())
    _queue(host, "x", "y")
    host._serve_waiting(("b", S))
    assert not woken and ran  # no worker: the calling thread serves batches until the flow says drain
    assert host.view("b", S).depth == 0
    host.close()


def test_a_timer_that_comes_due_puts_one_message_and_a_replaced_or_cancelled_one_puts_none():
    host = ReceiveHost(SessionTurnMailbox(), plugin=Inbox(merge="per_message"), open_sessions={S})
    host.bind("b", S, lambda text: text)
    key, token = ("b", S, "t"), object()
    puts: list[Envelope] = []
    host.put = lambda env, **kw: puts.append(env)  # type: ignore[method-assign]
    host._timers[key] = (0.0, token)
    host._fire_timer(key, token)  # armed and current: its message is put
    assert [e.body for e in puts] == ["t"] and key not in host._timers
    host._timers[key] = (0.0, object())
    host._fire_timer(key, token)  # a notice for a timer that was replaced: nothing
    assert len(puts) == 1
    assert host.cancel_timer("b", S, "t") is True and host.cancel_timer("b", S, "t") is False
    host.close()
