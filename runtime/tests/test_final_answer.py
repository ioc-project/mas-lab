#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The final answer of a turn is the last model reply; a tool result is never returned as the answer."""

from __future__ import annotations

from mas.runtime.kernel.client_response import NO_TEXT_ANSWER, final_answer_from_run
from mas.runtime.kernel.state import RunEvent, RunLedger


def _run(*rows: tuple[str, str]) -> RunLedger:
    run = RunLedger()
    for i, (kind, text) in enumerate(rows, start=1):
        run.append(RunEvent(correlation_id=i, response_kind=kind, next_step="LLM_CALL", text=text))
    return run


def test_the_answer_is_the_last_model_reply() -> None:
    reply = final_answer_from_run(_run(("TOOL_RESULT", "raw file"), ("MODEL_TEXT", " The plan. ")))
    assert (reply.content, reply.finish_reason) == ("The plan.", "stop")


def test_an_empty_last_model_reply_does_not_return_the_tool_result_before_it() -> None:
    reply = final_answer_from_run(_run(("TOOL_RESULT", "Role-confidential file"), ("MODEL_TEXT", "")))
    assert (reply.content, reply.finish_reason) == (NO_TEXT_ANSWER, "error")
    assert "Role-confidential" not in reply.content


def test_a_turn_that_ends_on_a_tool_result_has_no_answer() -> None:
    reply = final_answer_from_run(_run(("MODEL_TEXT", "calling"), ("TOOL_RESULT", "raw output")))
    assert (reply.content, reply.finish_reason) == (NO_TEXT_ANSWER, "error")


def test_an_engine_error_ends_the_turn_with_its_message() -> None:
    reply = final_answer_from_run(_run(("TOOL_RESULT", "raw"), ("ERROR", "model call failed")))
    assert (reply.content, reply.finish_reason) == ("model call failed", "error")


def test_an_empty_run_has_no_answer() -> None:
    assert final_answer_from_run(RunLedger()).finish_reason == "error"


def test_a_turn_cut_on_purpose_is_cancelled_not_an_error() -> None:
    from mas.runtime.kernel.client_response import client_response_from_run

    run = RunLedger()
    run.append(
        RunEvent(correlation_id=1, response_kind="ERROR", next_step="STOP", text="cancelled", finish_reason="cancelled")
    )
    assert final_answer_from_run(run).finish_reason == "cancelled"
    assert client_response_from_run(run).finish_reason == "cancelled"


def test_the_failure_class_of_the_engine_error_goes_to_the_client_response() -> None:
    from mas.runtime.kernel.client_response import client_response_from_run
    from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass, failure_class_of

    run = RunLedger()
    run.append(
        RunEvent(
            correlation_id=1, response_kind="ERROR", next_step="STOP", text="budget exceeded", failure_class="fatal"
        )
    )
    assert final_answer_from_run(run).failure_class == "fatal"
    assert client_response_from_run(run).failure_class == "fatal"
    assert final_answer_from_run(_run(("MODEL_TEXT", "fine"))).failure_class == ""
    wrapped = RuntimeError("turn failed")
    wrapped.__cause__ = ClassifiedFailure("cut", failure_class=FailureClass.FATAL)
    assert failure_class_of(wrapped) == "fatal" and failure_class_of(RuntimeError("x")) == ""
