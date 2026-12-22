#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a human answer does to each kind of hold, row by row of the table ``answer`` of ``kernel.yaml``."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.hitl_step import apply_hitl_resolve
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger
from mas.runtime.machines.gov import gov_enter_hitl_pending
from mas.runtime.schema.egress import EmitClientResponse, InvokeEngineIo, NoOp
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlResolve

CHOICE = HitlResolveChoice


@pytest.fixture
def peers(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The peer events the kernel sends from now on, in order."""
    seen: list[str] = []
    real = QProduct.peer

    def peer(self: QProduct, event: str, **args: object) -> None:
        seen.append(event)
        real(self, event, **args)

    monkeypatch.setattr(QProduct, "peer", peer)
    yield seen
    seen.clear()


def _held_call(q: QProduct, request_id: int, tool: str = "calc", pending: str = "TOOL_CALL") -> None:
    gov_enter_hitl_pending(q, request_id=request_id, pending_schedule=pending, tool_name=tool)  # type: ignore[arg-type]


def _parked(q: QProduct, request_id: int, text: str = "result") -> None:
    event = EngineIoReturn(
        correlation_id=request_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", tool_name="web", text=text
    )
    gov_enter_hitl_pending(
        q,
        request_id=request_id,
        pending_schedule="NONE",
        tool_name="web",
        ingress_return=event.model_dump(mode="json"),
    )


def _answer(q: QProduct, run: RunLedger, request_id: int, choice: HitlResolveChoice, **kw):
    return apply_hitl_resolve(
        q, run, HitlResolve(request_id=request_id, resolution=choice), config=KernelConfig(), **kw
    )


def test_an_answer_nobody_waits_for_changes_nothing(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    del peers[:]
    out = _answer(q, run, 99, CHOICE.BLOCK)
    assert out == [NoOp()] and set(q.hitl_holds) == {3} and peers == [] and run.events == ()


def test_a_parked_result_waits_when_nobody_can_evaluate(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _parked(q, 4)
    del peers[:]
    out = _answer(q, run, 4, CHOICE.ALLOW)  # no evaluate: the result cannot be committed
    assert out == [NoOp()] and set(q.hitl_holds) == {4} and peers == [] and run.events == ()


def test_allowing_a_parked_result_commits_it_and_marks_the_turn() -> None:
    q, run = QProduct(), RunLedger()
    _parked(q, 4, "the page")
    evaluate = MagicMock(return_value=[])
    _answer(q, run, 4, CHOICE.ALLOW, evaluate=evaluate)
    assert q.hitl_results_approved_turn is True and q.hitl_holds == {}
    assert run.latest() is not None and run.latest().text == "the page"
    evaluate.assert_called_once()


def test_blocking_a_parked_result_ends_every_hold_and_every_wait() -> None:
    q, run = QProduct(), RunLedger()
    _parked(q, 4)
    _parked(q, 5)
    q.apply("calls", "register", cid=6, kind="TOOL", op="TOOL_CALL")
    evaluate = MagicMock()
    out = _answer(q, run, 4, CHOICE.BLOCK, evaluate=evaluate)
    evaluate.assert_not_called()
    assert q.hitl_holds == {} and q.calls.waits == ()
    assert [type(s) for s in out] == [EmitClientResponse]


def test_skipping_a_parked_result_keeps_the_other_holds_and_the_waits() -> None:
    q, run = QProduct(), RunLedger()
    _parked(q, 4)
    _parked(q, 5)
    q.apply("calls", "register", cid=6, kind="TOOL", op="TOOL_CALL")
    _answer(q, run, 4, CHOICE.SKIP, evaluate=MagicMock(return_value=[]))
    assert set(q.hitl_holds) == {5} and 6 in {w.correlation_id for w in q.calls.waits}
    assert run.latest() is not None and run.latest().next_step == "LLM_CALL"


def test_terminating_on_a_held_call_stops_the_session_and_drops_every_hold(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    _held_call(q, 4, "search")
    q.dp, q.scheduled_egress = DpState.AWAITING_INGRESS, "TOOL_CALL"
    del peers[:]
    out = _answer(q, run, 3, CHOICE.TERMINATE)
    assert out == [NoOp()]
    assert (q.ctrl, q.dp, q.scheduled_egress) == (LifecycleState.STOPPED, DpState.IDLE, "NONE")
    assert q.hitl_holds == {} and peers == ["terminated", "hold_cleared"]
    assert q.calls.tool_name == "calc"  # the held call is the one the answer was about


@pytest.mark.parametrize("evaluate", [None, MagicMock(return_value=[])])
def test_terminating_on_a_parked_result_stops_the_session_and_drops_every_hold(peers: list[str], evaluate) -> None:
    q, run = QProduct(), RunLedger()
    _parked(q, 4)
    _held_call(q, 5, "search")
    q.dp = DpState.AWAITING_INGRESS
    del peers[:]
    out = _answer(q, run, 4, CHOICE.TERMINATE, **({} if evaluate is None else {"evaluate": evaluate}))
    assert out == [NoOp()]
    assert (q.ctrl, q.dp) == (LifecycleState.STOPPED, DpState.IDLE)
    assert q.hitl_holds == {} and peers == ["terminated", "hold_cleared"]
    assert run.events == ()  # the parked result is dropped, not committed
    if evaluate is not None:
        evaluate.assert_not_called()


def test_an_approval_of_a_hold_with_nothing_to_schedule_changes_nothing(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3, pending="NONE")
    del peers[:]
    out = _answer(q, run, 3, CHOICE.ALLOW)
    assert out == [NoOp()] and set(q.hitl_holds) == {3} and peers == [] and q.calls.tool_name == "calc"


def test_blocking_a_held_call_answers_it_and_ends_the_turn(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    _held_call(q, 4, "search")
    del peers[:]
    out = _answer(q, run, 3, CHOICE.BLOCK)
    assert peers[:2] == ["hold_denied", "hold_cleared"]
    assert q.hitl_holds == {} or set(q.hitl_holds) == {4}  # the turn ended with its holds (the table of end_turn)
    assert run.latest() is not None and (run.latest().tool_name, run.latest().next_step) == ("calc", "STOP")
    assert q.hitl_block_committed is True and [type(s) for s in out] == [EmitClientResponse]


def test_skipping_a_held_call_with_calls_still_running_waits_for_them(peers: list[str]) -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    q.apply("calls", "register", cid=9, kind="TOOL", op="TOOL_CALL")
    q.scheduled_egress = "TOOL_CALL"
    del peers[:]
    out = _answer(q, run, 3, CHOICE.SKIP)
    assert out == [NoOp()] and peers == ["hold_denied", "hold_cleared"]
    assert (q.dp, q.scheduled_egress) == (DpState.AWAITING_INGRESS, "NONE")
    assert q.hitl_skip_committed is True and q.calls.tool_name == "calc"
    assert run.latest() is not None and run.latest().next_step == "LLM_CALL"


def test_skipping_the_last_held_call_hands_the_turn_to_the_pattern() -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    out = _answer(q, run, 3, CHOICE.SKIP)
    assert out == [NoOp()] and q.dp is DpState.EVALUATING
    assert q.calls.tool_name == "" and q.scheduled_egress == "NONE"


def test_skipping_a_held_call_starts_the_next_queued_one() -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    q.apply("calls", "queue", items=[{"tool_name": "next", "tool_arguments": {}}])
    out = _answer(q, run, 3, CHOICE.SKIP)
    assert [type(s) for s in out] == [InvokeEngineIo] and q.calls.queued == ()
    assert q.dp is DpState.AWAITING_INGRESS and q.calls.tool_name == "next"


def test_skipping_a_held_call_whose_queued_calls_are_all_refused_hands_the_turn_to_the_pattern() -> None:
    q, run = QProduct(), RunLedger()
    _held_call(q, 3)
    q.apply("facts", "blacklist", tool="next")
    q.apply("calls", "queue", items=[{"tool_name": "next", "tool_arguments": {}}])
    out = _answer(q, run, 3, CHOICE.SKIP)
    assert out == [NoOp()] and q.calls.queued == () and q.dp is DpState.EVALUATING
