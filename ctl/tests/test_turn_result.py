#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

from mas.ctl.ui.turn_result import turn_failure_message, turn_to_agent_result


def test_turn_failure_message_includes_governance_reason() -> None:
    turn = SimpleNamespace(
        responses=[],
        text="",
        trace=SimpleNamespace(
            client_responses=[],
            boundary_errors=[SimpleNamespace(code="GOV_BLOCK", message="beta is denied")],
        ),
    )
    mapped = turn_to_agent_result(turn)  # type: ignore[arg-type]
    assert mapped.status == "error"
    assert "beta is denied" in mapped.error_message
    assert turn_failure_message(turn, "worker") == "agent 'worker' turn failed: beta is denied"  # type: ignore[arg-type]


def test_react_without_a_text_answer_is_a_failed_turn_the_inbox_raises() -> None:
    """An empty last model reply ends the turn with the error answer; the turn counts as failed, so the inbox takes
    its error path (the agent's ``turn_end`` ``error`` decision) instead of sending the message as an answer."""
    from mas.ctl.session.controller import SessionController
    from mas.runtime.kernel.client_response import NO_TEXT_ANSWER, final_answer_from_run
    from mas.runtime.kernel.state import RunLedger

    answer = final_answer_from_run(RunLedger())
    turn = SimpleNamespace(
        responses=[answer],
        text=answer.content,
        awaiting_hitl=False,
        trace=SimpleNamespace(client_responses=[answer], boundary_errors=[]),
    )
    assert turn_to_agent_result(turn).status == "error"  # type: ignore[arg-type]
    controller = SimpleNamespace(agent_id="worker")
    try:
        SessionController._inbox_text(controller, turn)  # type: ignore[arg-type]
    except RuntimeError as exc:
        assert NO_TEXT_ANSWER in str(exc)
    else:
        raise AssertionError("the inbox must raise for a turn with no text answer")


def test_a_run_whose_last_turn_ended_in_error_is_an_error_run() -> None:
    from mas.ctl.benchmark.runner import turn_failure

    text = "LLM completion truncated inside a tool call"
    cut = SimpleNamespace(responses=[SimpleNamespace(content=text, finish_reason="error")])
    done = SimpleNamespace(responses=[SimpleNamespace(content="The plan.", finish_reason="stop")])
    assert turn_failure(cut).startswith("LLM completion truncated")
    assert turn_failure(done) == ""
