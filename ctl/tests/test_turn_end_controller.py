#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A user turn of an agent with a ``turn_end`` runs in its inbox: its trace is fixed by the turn, a failure takes the
error path, and a turn that waits for a human ends once the answer carries it on."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from mas.ctl.session.controller import SessionController
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.lib.comm.turn_end import current_turn_id
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.contracts.turn_end import build_turn_end
from mas.runtime.schema.egress import EmitClientResponse

END = {"call": "send", "with": {"to": "a2", "end": True}}


def _trace(text: str = "", *, error: bool = False, paused: bool = False) -> Any:
    response = EmitClientResponse(content=text, finish_reason="error" if error else "stop")
    return SimpleNamespace(
        client_responses=[response] if text else [], hitl_requests=[], boundary_errors=[], awaiting_hitl=paused
    )


class _Instance:
    """A kernel stand-in: the user's text gives ``first``, a human's answer gives ``answer``."""

    def __init__(self, first: Any, answer: Any = None) -> None:
        self.driver = SimpleNamespace(ctx=AutoCtxAssembler(), subscribe_exchange=lambda plugin: None)
        self.first, self.answer = first, answer

    async def arun_user_text(self, text: str, **_: Any) -> Any:
        return self.first

    async def afeed(self, event: Any) -> Any:
        return self.answer


def _setup(instance: _Instance, **params: Any) -> tuple[SessionController, list[tuple[str, dict, Any, str]]]:
    calls: list[tuple[str, dict, Any, str]] = []

    def call(name: str, args: dict[str, Any], headers: Any = None) -> str:
        calls.append((name, dict(args), headers, current_turn_id("a1")))
        return "delivered"

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.set_turn_end("a1", build_turn_end({"params": {"end": END, **params}}), call=call)
    controller = SessionController(instance=instance, display=None, agent_id="a1", session_id="s1")  # type: ignore[arg-type]
    controller.turn_end_inbox = host
    return controller, calls


def test_the_same_user_turn_has_the_same_trace_when_it_is_replayed() -> None:
    first, calls = _setup(_Instance(_trace("a1 done")))
    asyncio.run(first.arun_turn("go", auto_hitl=False))
    again, calls_again = _setup(_Instance(_trace("a1 done")))  # the turn run again from a checkpoint before it
    asyncio.run(again.arun_turn("go", auto_hitl=False))
    asyncio.run(again.arun_turn("go", auto_hitl=False))  # the next user turn
    assert calls[0][3] == calls_again[0][3]  # one id: the receiver drops the repeat
    assert calls_again[1][3] != calls_again[0][3]


def test_a_failed_user_turn_takes_the_error_path_and_is_shown_as_failed() -> None:
    error = {"call": "send", "with": {"to": "a2", "end": True}}
    controller, calls = _setup(_Instance(_trace("model down", error=True)), error=error)
    result = asyncio.run(controller.arun_turn("go", auto_hitl=False))
    assert [(name, headers) for name, _, headers, _ in calls] == [("send", {"x-mas-turn-error": "a1"})]
    assert result.responses[0].finish_reason == "error"
    controller, calls = _setup(_Instance(_trace("model down", error=True)))  # no error call: shown as before
    assert asyncio.run(controller.arun_turn("go", auto_hitl=False)).responses[0].content == "model down" and calls == []


def test_a_turn_that_waits_for_a_human_ends_once_the_answer_carries_it_on() -> None:
    controller, calls = _setup(_Instance(_trace(paused=True), _trace("a1 approved")))
    paused = asyncio.run(controller.arun_turn("go", auto_hitl=False))
    assert paused.awaiting_hitl and calls == []  # not over: no turn end call
    done = asyncio.run(controller.asubmit_hitl(SimpleNamespace(), auto_hitl=False))
    assert done.text == "a1 approved"
    ((name, args, _, tid),) = calls
    assert (name, args["message"]) == ("send", "a1 approved") and tid.endswith(":a1:1")  # the paused turn's id


def test_a_user_turn_past_its_bound_runs_no_turn_and_returns_what_the_inbox_said() -> None:
    error = {"call": "send", "with": {"to": "a2", "end": True}}
    controller, calls = _setup(_Instance(_trace("a1 done")), error=error, max_turns=1)
    asyncio.run(controller.arun_turn("go", turn_id="t1", auto_hitl=False))
    again = asyncio.run(controller.arun_turn("go", turn_id="t1", auto_hitl=False))  # the same request, at its bound
    assert again.responses[0].finish_reason == "error" and "round_limit" in again.text
    assert [headers for _, _, headers, _ in calls] == [None, {"x-mas-turn-error": "a1", "x-mas-turn-bound": "a1"}]


def test_a_peer_turn_that_waits_for_a_human_ends_once_when_the_operator_answers_the_entry() -> None:
    from mas.ctl.executor.mas_session import make_workflow_send
    from mas.ctl.executor.stacks import ChainHandles
    from mas.library.standard.lib.comm.message import message_envelope
    from mas.runtime.contracts.agent_comm import inbound_send

    handles = ChainHandles()
    held = _trace(paused=True)
    held.hitl_requests = [SimpleNamespace(request_id="r1")]
    peer = _Instance(held, _trace("a2 approved"))  # a2 asks a human, then goes on with the answer
    peer.kernel = SimpleNamespace(
        q=SimpleNamespace(holds=SimpleNamespace(by_id={1: None}))
    )  # its kernel holds the request
    send = make_workflow_send(
        SimpleNamespace(instances={"a2": peer}, bus=None), display=None, verbose=0, session_id="s1", handles=handles
    )
    host = handles.inbox_host("a2", send, "s1")
    calls: list[tuple[str, str, str, str]] = []

    def call(name: str, args: dict[str, Any], headers: Any = None) -> str:
        calls.append((name, args["message"], current_turn_id("a2"), inbound_send().sender))
        return "delivered"

    host.set_turn_end(
        "a2", build_turn_end({"params": {"end": {"call": "send", "with": {"to": "a3", "end": True}}}}), call=call
    )
    entry = SessionController(
        instance=_Instance(_trace("a1 done")), display=None, agent_id="a1", session_id="s1", held=handles.held
    )  # type: ignore[arg-type]
    env, _ = message_envelope(sender="a1", recipient="a2", body="check this", session="s1", intent="inform")

    async def run() -> tuple[Any, Any]:
        await host.aput(env)  # a1's message starts a turn of a2, which stops for a human
        asked = await entry.arun_turn("go", auto_hitl=False)
        return asked, await entry.asubmit_hitl(SimpleNamespace(request_id="r1"), auto_hitl=False)

    asked, done = asyncio.run(run())
    assert (
        asked.awaiting_hitl and asked.trace.hitl_requests == held.hitl_requests
    )  # the operator is asked a2's question
    assert done.text == "a2 approved" and not done.awaiting_hitl and handles.held == {}
    ((name, message, tid, sender),) = calls  # a2's turn ended once, when the answer carried it on
    assert (name, message, sender) == ("send", "a2 approved", "a1") and tid.endswith(":a2:1")


def test_a_steer_on_an_idle_agent_begins_its_turn_in_the_slot_of_the_inbox() -> None:
    """An operator steer is a message to the agent like any other: the slot is active while the kernel takes it
    and idle again after (kernel-invariants#7)."""
    seen: list[tuple[str, str]] = []

    class Steered(_Instance):
        async def afeed(self, event: Any) -> Any:
            seen.append((type(event).__name__, controller.turn_end_inbox._state(("a1", "s1", ""))))
            return self.answer

    controller, _ = _setup(Steered(_trace("never"), _trace("a1 steered")))
    asyncio.run(controller.arun_turn("/steer take another look", auto_hitl=False))
    assert seen == [("OperatorSteerReceived", "active")]
    assert controller.turn_end_inbox._state(("a1", "s1", "")) == "idle"


def test_a_steer_on_a_paused_session_starts_no_turn() -> None:
    import pytest
    from mas.runtime.contracts.control import SessionPaused
    from mas.runtime.session import SessionStatus

    fed: list[Any] = []

    class Steered(_Instance):
        async def afeed(self, event: Any) -> Any:
            fed.append(event)
            return self.answer

    controller, _ = _setup(Steered(_trace("never"), _trace("x")))
    controller.managed_session = SimpleNamespace(session_id="s1", status=SessionStatus.PAUSED, pause_reason="p")  # type: ignore[assignment]
    with pytest.raises(SessionPaused):
        asyncio.run(controller.arun_turn("/steer now", auto_hitl=False))
    assert fed == []
