#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Each agent of a session owns its inbox: a send lands in the recipient's, never in a shared one."""

from __future__ import annotations

import asyncio

import pytest
from mas.ctl.executor.stacks import ChainHandles, bind_drain_timeout, reset_drain_timeout
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.runtime.boundary.agentcomm.protocol import AgentCommError


def _turn(log: list[tuple[str, str]]):
    async def run(agent: str, task: str, *_: object) -> str:
        log.append((agent, task))
        return f"{agent} ok"

    return run


def test_every_agent_has_its_own_host() -> None:
    handles = ChainHandles()
    run = _turn([])
    a = handles.inbox_host("a", run, "s1")
    b = handles.inbox_host("b", run, "s1")
    assert a is not b
    assert handles.inbox_host("a", run, "s1") is a
    assert set(handles.hosts) == {"a", "b"}


def test_a_send_reaches_the_recipients_own_inbox_only() -> None:
    log: list[tuple[str, str]] = []
    handles = ChainHandles()
    run = _turn(log)
    link = LocalAgentComm(run, agent_id="a", session="s1", inbox_of=lambda agent: handles.inbox_host(agent, run, "s1"))
    asyncio.run(link.asend("b", "hello"))
    assert [agent for agent, _ in log] == ["b"]
    assert handles.hosts["b"].counts.delivered == 1
    assert "a" not in handles.hosts or handles.hosts["a"].counts.delivered == 0


def test_a_duplicate_is_dropped_by_the_recipient_not_by_a_shared_window() -> None:
    from mas.library.standard.lib.comm.message import message_envelope

    ran: list[str] = []
    handles = ChainHandles()
    run = _turn([])
    for agent in ("b", "c"):
        handles.inbox_host(agent, run, "s1").bind(agent, "s1", lambda text, agent=agent: ran.append(agent) or "ok")
    to_b, _ = message_envelope(sender="a", recipient="b", body="x", session="s1", message_id="m1")
    to_c, _ = message_envelope(sender="a", recipient="c", body="x", session="s1", message_id="m1")
    handles.hosts["b"].put(to_b)
    handles.hosts["c"].put(to_c)
    handles.hosts["b"].put(to_b)
    assert ran == ["b", "c"]


def test_drain_waits_for_every_busy_host_and_repeats_until_all_are_quiet() -> None:
    class Busy:
        def __init__(self, busy_for: int) -> None:
            self.busy_for = busy_for
            self.waited = 0

        def async_idle(self) -> bool:
            return self.busy_for <= 0

        def wait_quiet(self, timeout_s: float) -> None:
            self.waited += 1
            self.busy_for -= 1

    handles = ChainHandles()
    a, b = Busy(2), Busy(1)
    handles.hosts.update({"a": a, "b": b})
    handles.drain()
    # a pass waits on every host, then looks again, until none is busy
    assert (a.waited, b.waited) == (2, 2)


def test_a_session_with_no_turn_yet_has_no_inbox_to_hand_out() -> None:
    handles = ChainHandles()
    assert handles.host_of("a") is None
    handles.run_turn = _turn([])
    handles.session_id = "s1"
    assert handles.host_of("a") is handles.hosts["a"]


def test_the_run_sets_the_drain_timeout_and_one_inbox_may_use_all_of_it() -> None:
    class Slow:
        given: list[float] = []

        def async_idle(self) -> bool:
            return True

        def wait_quiet(self, timeout_s: float) -> None:
            self.given.append(timeout_s)

    assert ChainHandles().turn_wait_s is None  # no limit unless the run sets one
    token = bind_drain_timeout(600)
    try:
        handles = ChainHandles()
    finally:
        reset_drain_timeout(token)
    assert handles.turn_wait_s == 600.0
    assert handles.turn_lock("a").wait_s == 600.0
    host = Slow()
    handles.hosts["a"] = host
    handles.drain()
    assert host.given and host.given[0] > 590  # not capped at a fixed per-agent wait


def test_drain_fails_once_the_run_budget_is_spent() -> None:
    class Stuck:
        def async_idle(self) -> bool:
            return False

        def wait_quiet(self, timeout_s: float) -> None:
            assert timeout_s <= 0.05

    handles = ChainHandles(turn_wait_s=0.05)
    handles.hosts["a"] = Stuck()
    with pytest.raises(AgentCommError, match="did not drain"):
        handles.drain()
