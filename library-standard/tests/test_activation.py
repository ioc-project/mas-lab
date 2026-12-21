# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Who is active: the state table of one slot, and the end of a turn at its send for every design pattern."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from mas.library.standard.lib.comm import turn_end
from mas.library.standard.lib.comm.activation import ACTIVE, EVENTS, IDLE, WAITING, Activation, Refused
from mas.runtime.contracts.turn_end import PASSED, bound_turn_passed
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState, RunEvent
from mas.runtime.machines.design_pattern.decision import CallTool, Decision, Turn
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EmitClientResponse


def test_a_slot_moves_idle_active_waiting_active_idle() -> None:
    slot = Activation()
    assert slot.state == IDLE
    slot.on("start")
    assert slot.state == ACTIVE
    slot.on("delegate")
    slot.on("delegate")  # a fan-out: two answers are open
    assert slot.state == WAITING
    slot.on("answer")
    assert slot.state == WAITING
    slot.on("answer")
    assert slot.state == ACTIVE
    slot.on("finish")
    assert slot.state == IDLE


@pytest.mark.parametrize("state", [IDLE, ACTIVE, WAITING])
@pytest.mark.parametrize("event", sorted(EVENTS))
def test_every_state_and_event_has_a_row(state: str, event: str) -> None:
    """Kills: a hole in the table (an event nobody decided for a state)."""
    slot = Activation()
    if state != IDLE:
        slot.on("start")
    if state == WAITING:
        slot.on("delegate")
    try:
        slot.on(event)
    except Refused:
        pass  # a refusal is a row too


def test_an_answer_with_no_open_call_is_refused() -> None:
    with pytest.raises(Refused):
        Activation().on("answer")


class _Loop(DesignPatternPlugin):
    """A design pattern of its own: it would call a tool again whatever the turn did."""

    plugin_id = "loop@test"

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        return turn.data, CallTool(name="again")


@pytest.mark.parametrize("next_step", ["LLM_CALL", "TOOL_CALL", "PARALLEL_TOOL_CALLS"])
def test_a_turn_that_passed_its_token_makes_no_more_calls_in_any_pattern(next_step: str) -> None:
    """Kills: only react stopped at the end send; every other pattern went on to its next model or tool call."""
    kernel = RuntimeKernel(plugin=_Loop(), config=KernelConfig(agent_id="db"))
    kernel.run.append(RunEvent(correlation_id=1, response_kind="TOOL_RESULT", next_step=next_step, text="ok"))
    kernel.q.dp = DpState.EVALUATING
    with bound_turn_passed(lambda agent: agent == "db"):
        out = kernel._evaluate_loop(kernel.q, kernel.run, kernel.config)
    assert out == [EmitClientResponse(content=PASSED, finish_reason="stop")]
    assert kernel.q.dp == DpState.IDLE


def test_an_open_turn_goes_on_in_any_pattern() -> None:
    kernel = RuntimeKernel(plugin=_Loop(), config=KernelConfig(agent_id="db"))
    kernel.run.append(RunEvent(correlation_id=1, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="ok"))
    kernel.q.dp = DpState.EVALUATING
    out = kernel._evaluate_loop(kernel.q, kernel.run, kernel.config)
    assert not any(isinstance(item, EmitClientResponse) for item in out)


def test_the_turn_log_is_idle_after_its_termination() -> None:
    log = turn_end.TurnLog(agent="a")
    assert log.state == ACTIVE
    log.sent.append(("b", "inform", "m1"))
    assert log.state == IDLE


def test_a_turn_event_names_its_request_its_slot_and_its_hop() -> None:
    """Kills: a turn event with only the turn id, so telemetry could not join request, context and hop."""
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.runtime.contracts.agent_comm import bound_context
    from mas.runtime.contracts.turn_end import build_turn_end

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("a", "s1", lambda text: "done")
    host.set_turn_end("a", build_turn_end({"params": {}}))
    trace = "ab" * 16
    with bound_context("ctx-1"):
        host.run_request("a", "s1", "go", trace=trace)
    event = next(e for e in host.events if e.kind == "turn_end")
    assert (event.trace, event.context, event.id) == (trace, "ctx-1", f"turn-end:{trace}:a:1")


def _host_with(agent: str, **params: object) -> object:
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.runtime.contracts.turn_end import build_turn_end

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.set_turn_end(agent, build_turn_end({"params": params}))
    return host


def test_a_turn_may_not_leave_more_delegations_open_than_max_delegations() -> None:
    """Kills: no way to bound the fan-out of a turn."""
    from mas.runtime.contracts.agent_comm import AgentCommError

    host = _host_with("a", max_delegations=1)
    with host.waiting_on_call("a", "s1", delegation=True):
        with pytest.raises(AgentCommError, match="limit is 1"), host.waiting_on_call("a", "s1", delegation=True):
            pass
    with host.waiting_on_call("a", "s1", delegation=True):  # answered: the slot is free again
        pass
    assert host._slots == {}


def test_max_delegations_zero_makes_an_agent_delegate_nothing_and_unset_bounds_nothing() -> None:
    from mas.runtime.contracts.agent_comm import AgentCommError

    with pytest.raises(AgentCommError), _host_with("a", max_delegations=0).waiting_on_call("a", "s1", delegation=True):
        pass
    free = _host_with("a")
    with free.waiting_on_call("a", "s1", delegation=True), free.waiting_on_call("a", "s1", delegation=True):
        pass


def test_a_delegation_chain_deeper_than_max_depth_is_refused() -> None:
    from mas.runtime.contracts.agent_comm import AgentCommError, bound_depth

    host = _host_with("a", max_depth=2)
    with bound_depth(1), host.waiting_on_call("a", "s1", delegation=True):
        pass
    with bound_depth(2), pytest.raises(AgentCommError, match="limit is 2"):
        host.waiting_on_call("a", "s1", delegation=True).__enter__()


def test_a_relay_forwards_the_message_unchanged_and_runs_no_turn() -> None:
    """A non-active agent queues or forwards; it adds nothing and never becomes active."""
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.library.standard.plugins.receive_api.forward import Forward

    got: list[object] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"}, forward=lambda env, **kw: got.append(env) or "ok")
    host.set_plugin("relay", Forward(to="b"))
    env, _ = message_envelope(sender="a", recipient="relay", body="as is", session="s1", intent="inform", fields={})
    host.put(env)
    assert [(e.body, e.recipient, e.sender) for e in got] == [("as is", "b", "a")]
    assert host._slots == {}  # the relay never held a slot: it was never active


def test_a_delegated_turn_runs_one_delegation_deeper_than_its_caller() -> None:
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.runtime.contracts.agent_comm import bound_depth, current_depth

    seen: list[int] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("b", "s1", lambda text: seen.append(current_depth()) or "done")
    env, _ = message_envelope(sender="a", recipient="b", body="do it", session="s1", intent="task", fields={})
    with bound_depth(1):
        host.put(env)
    env, _ = message_envelope(sender="a", recipient="b", body="fyi", session="s1", intent="inform", fields={})
    host.put(env)
    assert seen[0] == 2


def test_a_request_from_a_protocol_layer_enters_the_inbox_like_any_message() -> None:
    """Kills: a request that came in over a stack (A2A) ran the session turn directly, around the agent's inbox."""
    import asyncio

    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.library.standard.lib.stack.agent_comm import inbound_envelope, turn_handler
    from mas.runtime.contracts.agent_comm import current_hop

    seen: list[tuple[str, str]] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("b", "s1", lambda text: seen.append((text, current_hop(), *[str(sorted(host._slots))])) or "done")
    handle = turn_handler(lambda *a: "direct", "b", host)
    env = inbound_envelope("hi", sender="a", intent="task", context_id="c1", session="s1")
    env = env.with_(meta={"task_id": "t-7"})
    assert asyncio.run(handle(env)) == "done"
    assert [e.kind for e in host.events][:1] == ["put"]  # it went through the inbox
    assert seen[0][1] == "t-7" and "('b', 's1', 'c1')" in seen[0][2]  # the hop, and the slot was active
    assert host._slots == {}


def test_observability_records_of_a_turn_carry_the_request_trace() -> None:
    """Kills: native records that cannot be joined to the request (the trace id was on the wire only)."""
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.runtime.contracts.observability import TransitionEvent

    seen: list[dict] = []
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind("b", "s1", lambda text: seen.append(TransitionEvent("c", "m", "p").to_dict()) or "ok")
    trace = "0af7651916cd43dd8448eb211c80319c"
    env, _ = message_envelope(
        sender="a", recipient="b", body="hi", session="s1", headers={"traceparent": f"00-{trace}-b7ad6b7169203331-01"}
    )
    host.put(env)
    assert seen[0]["trace_id"] == trace
    assert "trace_id" not in TransitionEvent("c", "m", "p").to_dict()  # outside a request there is none


def _all_slots(bound: int = 3):
    from mas.library.standard.lib.comm.activation import Slot

    return [Slot(t, o) for t in range(bound + 1) for o in range(bound + 1)]


def test_step_is_total_and_never_leaves_a_negative_slot() -> None:
    """The machine is a total function: every (slot, event) has a next slot and an output, and counters stay >= 0."""
    from mas.library.standard.lib.comm.activation import EVENTS, REFUSE, step

    for slot in _all_slots():
        for event in EVENTS:
            after, output = step(slot, event, limit=2)
            assert output and after.turns >= 0 and after.open >= 0
            if output == REFUSE:
                assert after == slot  # a refusal changes nothing


def test_the_outputs_say_what_the_host_does() -> None:
    from mas.library.standard.lib.comm.activation import BEGIN, COUNT, DRAIN, REFUSE, RESUME, WAIT, Slot, step

    assert step(Slot(), "start") == (Slot(1, 0), BEGIN)
    assert step(Slot(1, 0), "start") == (Slot(2, 0), COUNT)
    assert step(Slot(0, 1), "start") == (Slot(1, 1), BEGIN)  # a delegation waits, no turn runs: the message begins one
    assert step(Slot(1, 1), "start") == (Slot(2, 1), COUNT)
    assert step(Slot(1, 0), "delegate") == (Slot(1, 1), WAIT)
    assert step(Slot(1, 1), "answer") == (Slot(1, 0), RESUME)
    assert step(Slot(1, 2), "answer") == (Slot(1, 1), WAIT)
    assert step(Slot(1, 0), "finish") == (Slot(0, 0), DRAIN)
    assert step(Slot(2, 0), "finish") == (Slot(1, 0), COUNT)
    assert step(Slot(), "finish")[1] == REFUSE and step(Slot(1, 0), "answer")[1] == REFUSE
    assert step(Slot(1, 1), "delegate", limit=1)[1] == REFUSE


def test_random_event_sequences_keep_the_invariants() -> None:
    """Invariants: the state is read from the counters; idle means nothing is open; answers never exceed delegations;
    a slot that drains is idle. Every sequence of events, accepted or refused, keeps them."""
    import random

    from mas.library.standard.lib.comm.activation import DRAIN, EVENTS, IDLE, REFUSE, Slot, step

    rng = random.Random(7)
    for _ in range(300):
        slot, opened, answered = Slot(), 0, 0
        for _ in range(60):
            event = rng.choice(sorted(EVENTS))
            slot, output = step(slot, event, limit=rng.choice([None, 1, 3]))
            if output != REFUSE:
                opened += event == "delegate"
                answered += event == "answer"
            assert slot.turns >= 0 and slot.open >= 0
            assert slot.open == opened - answered and answered <= opened
            assert (slot.state == IDLE) == (slot.turns == 0 and slot.open == 0)
            assert (output == DRAIN) <= (slot.state == IDLE)


def test_a_slot_can_be_read_saved_and_put_back() -> None:
    slot = Activation()
    slot.on("start")
    slot.on("delegate")
    assert (slot.turns, slot.open, slot.state) == (1, 1, WAITING)
    saved = slot.encode()
    other = Activation()
    other.restore(saved)
    assert (other.turns, other.open) == (1, 1)
    third = Activation()
    third.slot = slot.slot
    assert third.encode() == saved
