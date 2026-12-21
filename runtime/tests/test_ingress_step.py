#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Ingress step unit tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.driver.obs_tap import ObservabilityOperator
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.ingress_step import apply_engine_io_return
from mas.runtime.kernel.runtime_context import runtime_binding
from mas.runtime.kernel.state import DpState, QProduct, RunEvent, RunLedger, ToolState
from mas.runtime.schema.egress import InvokeEngineIo, NoOp, RaiseBoundaryError
from mas.runtime.schema.envelope import INGRESS_ENVELOPE_SYMBOLS, EnvelopeSymbol
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.ingress import EngineIoReturn
from mas.runtime.schema.observability import ObsEventKind


def test_apply_engine_io_return_prefers_tool_metadata_for_correlation_id():
    q = QProduct()
    q.apply("calls", "register", cid=42, kind="TOOL", op="TOOL_CALL")
    q.assign("pending_tool_name", "tool_a")
    q.assign("pending_tool_args", {"from": "fallback"})
    q.apply("calls", "bind", cid=42, name="tool_b", args={"from": "by_cid"})

    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=42,
        response_kind="TOOL_RESULT",
        next_step="STOP",
        text="done",
    )
    config = KernelConfig()

    with (
        patch(
            "mas.runtime.kernel.ingress_step.run_ingress_validate_envelope",
            return_value=IngressGovDecision(action=GovernanceAction.ALLOW),
        ) as env_mock,
        patch(
            "mas.runtime.kernel.ingress_step.commit_engine_io_return",
            return_value=[NoOp()],
        ) as commit_mock,
    ):
        out = apply_engine_io_return(
            q,
            run,
            event,
            config=config,
            evaluate=MagicMock(),
        )

    env_ctx = env_mock.call_args.args[0]
    assert env_ctx.scheduled_op == "TOOL_CALL"
    assert env_ctx.tool_name == "tool_b"
    assert env_ctx.tool_arguments == {"from": "by_cid"}

    commit_mock.assert_called_once()
    assert out == [NoOp()]


def test_ingress_denied_closes_envelope() -> None:
    q = QProduct()
    q.assign("pending_engine_correlation_id", 2)
    q.assign("pending_tool_name", "web-search")
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="TOOL_RESULT",
        next_step="STOP",
        text="stale",
    )
    obs = ObservabilityOperator()
    config = KernelConfig()
    with runtime_binding(None, obs):
        out = apply_engine_io_return(
            q,
            run,
            event,
            config=config,
            evaluate=MagicMock(),
        )
    assert isinstance(out[0], RaiseBoundaryError)
    assert out[0].code == "INGRESS_DENIED"
    symbols = [e.payload.get("symbol") for e in obs.events if e.kind == ObsEventKind.ENVELOPE_ACTIVITY]
    assert EnvelopeSymbol.CONTRACT_END.value in symbols
    assert symbols == [s.value for s in INGRESS_ENVELOPE_SYMBOLS]


def test_hitl_hold_answered_by_turn_approval_still_runs_the_chain() -> None:
    q = QProduct()
    q.assign("hitl_results_approved_turn", True)
    q.assign("pending_tool_name", "web-search")
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="TOOL_RESULT",
        next_step="STOP",
        text="ok",
    )
    obs = ObservabilityOperator()
    config = KernelConfig(hitl_once_per_turn=True, hitl_on_tool_result=True)
    with (
        runtime_binding(None, obs),
        patch(
            "mas.runtime.kernel.ingress_step.commit_engine_io_return",
            return_value=[NoOp()],
        ) as commit_mock,
    ):
        out = apply_engine_io_return(
            q,
            run,
            event,
            config=config,
            evaluate=MagicMock(),
        )
    commit_mock.assert_called_once()
    assert out == [NoOp()]
    symbols = [e.payload.get("symbol") for e in obs.events if e.kind == ObsEventKind.ENVELOPE_ACTIVITY]
    assert EnvelopeSymbol.OBSERVABILITY_POST_EXECUTE.value in symbols
    assert EnvelopeSymbol.CONTRACT_END.value in symbols
    assert EnvelopeSymbol.GOVERNANCE_VALIDATE.value in symbols


def test_backtrack_decision_returns_session_boundary_signal_without_committing_error():
    q = QProduct()
    q.assign("pending_engine_correlation_id", 9)
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=9,
        response_kind="ERROR",
        next_step="STOP",
        text="connection refused",
    )

    with (
        patch(
            "mas.runtime.kernel.ingress_step.ingress_governance_valid",
            return_value=True,
        ),
        patch(
            "mas.runtime.kernel.ingress_step.run_ingress_validate_envelope",
            return_value=IngressGovDecision(
                action=GovernanceAction.BACKTRACK,
                message="connection refused",
            ),
        ),
    ):
        output = apply_engine_io_return(q, run, event, config=KernelConfig(), evaluate=MagicMock())

    assert isinstance(output[0], RaiseBoundaryError)
    assert output[0].code == "INGRESS_BACKTRACK"
    assert output[0].message == "connection refused"
    assert run.events == ()


def test_ingress_retry_reschedules_llm_call() -> None:
    """Typed engine ERROR + error_policy.retry → kernel re-emits LLM_CALL."""
    from mas.library.standard.plugins.governance.retry_on_error import ErrorPolicy, RetryOnErrorPlugin
    from mas.runtime.contracts.governance import GovTransitionFilter
    from mas.runtime.edge.gov_chain import RegisteredIngressPlugin
    from mas.runtime.kernel.types import ModelState

    q = QProduct()
    q.assign("pending_engine_correlation_id", 1)
    q.peers = q.peers._replace(model=ModelState.CALLING)
    q.peers = q.peers._replace(inflight_kind="MODEL")
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="ERROR",
        next_step="STOP",
        text="timeout",
        failure_class="transient",
        failure_code="TIMEOUT",
    )
    config = KernelConfig(
        ingress_governance_plugins=(
            RegisteredIngressPlugin(
                plugin=RetryOnErrorPlugin(
                    error_policy=ErrorPolicy(transient="retry", fatal="block"),
                ),
                filter=GovTransitionFilter(hook="ingress", response_kind=("ERROR",)),
            ),
        ),
        max_gov_retries=2,
    )
    obs = ObservabilityOperator()
    with runtime_binding(None, obs):
        out = apply_engine_io_return(
            q,
            run,
            event,
            config=config,
            evaluate=MagicMock(),
        )
    assert q.gov_retry_count == 1
    assert any(isinstance(sym, InvokeEngineIo) and sym.op == "LLM_CALL" for sym in out)


def test_ingress_skip_commits_under_original_cid_and_updates_tool_machine() -> None:
    """SKIP must use the ALLOW commit path: original envelope cid, empty text,
    M_tool EXECUTING → DONE. A sidecar append under a fresh cid skipped δ.
    """
    q = QProduct()
    q.assign("pending_engine_correlation_id", 7)
    q.peers = q.peers._replace(tool=ToolState.EXECUTING)
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=7,
        response_kind="TOOL_RESULT",
        next_step="LLM_CALL",
        text="secret-result",
    )
    evaluate = MagicMock(return_value=[NoOp()])
    with (
        patch(
            "mas.runtime.kernel.ingress_step.ingress_governance_valid",
            return_value=True,
        ),
        patch(
            "mas.runtime.kernel.ingress_step.run_ingress_validate_envelope",
            return_value=IngressGovDecision(action=GovernanceAction.SKIP),
        ),
    ):
        apply_engine_io_return(q, run, event, config=KernelConfig(), evaluate=evaluate)

    assert len(run.events) == 1
    committed = run.events[0]
    assert committed.correlation_id == 7
    assert committed.response_kind == "TOOL_RESULT"
    assert committed.text == ""
    # Kills: a governance skip recorded as an empty answer (a pattern reading it counted it as a reply).
    assert committed.outcome == "refusal"
    assert committed.next_step == "LLM_CALL"
    assert committed.seq == 1
    assert q.tool is ToolState.DONE
    evaluate.assert_called_once()


def _apply_ingress(action: GovernanceAction, event: EngineIoReturn, *, q: QProduct | None = None):
    q = q or QProduct()
    run = RunLedger()
    evaluate = MagicMock(return_value=[NoOp()])
    with (
        patch(
            "mas.runtime.kernel.ingress_step.ingress_governance_valid",
            return_value=True,
        ),
        patch(
            "mas.runtime.kernel.ingress_step.run_ingress_validate_envelope",
            return_value=IngressGovDecision(action=action),
        ),
    ):
        out = apply_engine_io_return(q, run, event, config=KernelConfig(), evaluate=evaluate)
    return q, run, out, evaluate


def test_ingress_skip_of_model_tool_call_does_not_schedule_the_tool() -> None:
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="MODEL_TEXT",
        next_step="TOOL_CALL",
        tool_name="web-search",
        tool_arguments={"q": "x"},
        text="",
    )
    q, run, _out, evaluate = _apply_ingress(GovernanceAction.SKIP, event)
    assert len(run.events) == 1
    assert run.events[0].response_kind == "MODEL_TEXT"
    assert run.events[0].next_step == "STOP"
    assert q.pending_tool_name == ""
    evaluate.assert_called_once()


def test_ingress_blacklist_skips_tool_result_and_sets_flag() -> None:
    q = QProduct()
    q.peers = q.peers._replace(tool=ToolState.EXECUTING)
    q.assign("pending_tool_name", "secret_tool")
    event = EngineIoReturn(
        correlation_id=3,
        response_kind="TOOL_RESULT",
        next_step="LLM_CALL",
        text="secret",
    )
    q, run, _out, evaluate = _apply_ingress(GovernanceAction.BLACKLIST, event, q=q)
    assert q.tool_blacklist == ("secret_tool",)
    assert run.events[0].text == ""
    evaluate.assert_called_once()


def test_ingress_terminate_does_not_append() -> None:
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="MODEL_TEXT",
        next_step="STOP",
        text="hi",
    )
    q, run, out, evaluate = _apply_ingress(GovernanceAction.TERMINATE, event)
    assert run.events == ()
    evaluate.assert_not_called()
    assert any(isinstance(sym, RaiseBoundaryError) and sym.code == "INGRESS_GOV_TERMINATE" for sym in out)


def test_ingress_block_does_not_append() -> None:
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="TOOL_RESULT",
        next_step="LLM_CALL",
        text="secret",
    )
    _q, run, out, evaluate = _apply_ingress(GovernanceAction.BLOCK, event)
    assert run.events == ()
    evaluate.assert_not_called()
    assert any(isinstance(sym, RaiseBoundaryError) for sym in out)


def test_preempted_decode_does_not_emit_a_finished_response() -> None:
    from mas.runtime.kernel.ingress_step import commit_engine_io_return

    q = QProduct()
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="MODEL_TEXT",
        next_step="STOP",
        text="Hello ",
        finish_reason="preempted",
    )
    evaluate = MagicMock(return_value=["should-not-run"])
    out = commit_engine_io_return(q, run, event, config=KernelConfig(), evaluate=evaluate)
    evaluate.assert_not_called()
    assert isinstance(out[0], NoOp)
    assert run.events[-1].text == "Hello "


def test_preempted_decode_aborts_model_not_done() -> None:
    from mas.runtime.kernel.ingress_step import commit_engine_io_return
    from mas.runtime.kernel.state import DpState, ModelState

    q = QProduct()
    q.peers = q.peers._replace(model=ModelState.CALLING)
    run = RunLedger()
    event = EngineIoReturn(
        correlation_id=1,
        response_kind="MODEL_TEXT",
        next_step="STOP",
        text="Hello ",
        finish_reason="preempted",
    )
    out = commit_engine_io_return(q, run, event, config=KernelConfig(), evaluate=MagicMock())
    assert isinstance(out[0], NoOp)
    assert q.model is ModelState.IDLE
    assert q.dp is DpState.CTX_BUILD


@pytest.mark.parametrize(
    ("kind", "left"),
    [("ERROR", 0), ("MODEL_TEXT", 0), ("TOOL_RESULT", 1)],  # a tool result starts the next queued call
)
def test_the_calls_queued_behind_a_result_run_only_after_a_tool_result(kind: str, left: int) -> None:
    # Kills: an error or a stop leaving the one-at-a-time queue to run (the rest of the batch went on after the
    # turn failed), or a tool result clearing it (the rest of the batch was dropped).
    from mas.runtime.kernel.ingress_step import commit_engine_io_return

    q = QProduct()
    q.apply(
        "calls", "queue", items=[{"tool_name": "b", "tool_arguments": {}}, {"tool_name": "c", "tool_arguments": {}}]
    )
    event = EngineIoReturn(correlation_id=1, response_kind=kind, next_step="LLM_CALL", text="x")
    commit_engine_io_return(q, RunLedger(), event, config=KernelConfig(), evaluate=MagicMock(return_value=[]))
    assert len(q.calls.queued) == left


def test_a_result_whose_queued_calls_are_all_refused_goes_to_the_pattern() -> None:
    # Kills: the row ``started`` that evaluates when no queued call left (a refused call is its own result).
    from mas.runtime.kernel.ingress_step import commit_engine_io_return

    q = QProduct()
    q.apply("facts", "blacklist", tool="b")
    q.apply("calls", "queue", items=[{"tool_name": "b", "tool_arguments": {}}])
    event = EngineIoReturn(correlation_id=1, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="x")
    evaluate = MagicMock(return_value=[NoOp()])
    out = commit_engine_io_return(q, RunLedger(), event, config=KernelConfig(), evaluate=evaluate)
    evaluate.assert_called_once()
    assert q.calls.queued == () and out == [NoOp()]


def test_a_turn_that_passed_its_token_clears_the_queue_it_stops_at_the_ingress() -> None:
    # Kills: the stop of a turn that passed its token leaving the queue of the batch behind it.
    from mas.runtime.contracts.turn_end import bound_turn_passed
    from mas.runtime.kernel.ingress_step import commit_engine_io_return

    q = QProduct()
    run = RunLedger()
    run.append(RunEvent(correlation_id=1, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="a"))
    q.apply("calls", "queue", items=[{"tool_name": "b", "tool_arguments": {}}])
    event = EngineIoReturn(correlation_id=2, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="x")
    with bound_turn_passed(lambda agent: True):
        out = commit_engine_io_return(q, run, event, config=KernelConfig(), evaluate=MagicMock())
    assert q.calls.queued == () and q.dp is DpState.IDLE
    assert [type(s).__name__ for s in out] == ["EmitClientResponse"]


def test_ingress_terminate_stops_the_session_and_the_turn() -> None:
    # Kills: a terminate verdict on a result that answers the client but leaves the session running.
    from mas.runtime.kernel.state import LifecycleState

    event = EngineIoReturn(correlation_id=1, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="x")
    q, run, out, evaluate = _apply_ingress(GovernanceAction.TERMINATE, event)
    assert q.ctrl is LifecycleState.STOPPED and q.dp is DpState.IDLE
    assert [e.code for e in out if isinstance(e, RaiseBoundaryError)] == ["INGRESS_GOV_TERMINATE"]
    assert run.events == () and not evaluate.called
