#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Apply ingress-side governance before τ append."""

from __future__ import annotations

import logging

from mas.runtime.boundary.gov.telemetry import get_bound_observability
from mas.runtime.boundary.ingress_validate import ingress_governance_valid
from mas.runtime.boundary.turn_end import PASSED, turn_passed
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control_pipeline import control_on_egress_gov, control_on_result
from mas.runtime.kernel.coord_hook import coord_after_ingress, coord_before_ingress
from mas.runtime.kernel.coupling import (
    apply_control_valid,
    apply_gov_error,
    apply_gov_terminate,
    apply_ingress_deny,
    gov_plugin_boundary_error,
)
from mas.runtime.kernel.egress_gate import emit_scheduled_egress
from mas.runtime.kernel.envelope import (
    EnvelopeContext,
    close_envelope,
    contract_kind_for_op,
    run_ingress_validate_envelope,
)
from mas.runtime.kernel.hitl_gate import emit_ingress_hitl_pause
from mas.runtime.kernel.inflight import dismiss_inflight, pending_for_validate
from mas.runtime.kernel.run_event import from_engine_return
from mas.runtime.kernel.state import DpState, QProduct, RunLedger, end_turn
from mas.runtime.machines.context import ctx_on_abort
from mas.runtime.machines.memory import memory_on_ingress
from mas.runtime.machines.model import model_on_abort, model_on_ingress, model_on_preempt
from mas.runtime.machines.session import session_on_done
from mas.runtime.machines.tool import tool_on_abort, tool_on_ingress
from mas.runtime.machines.transport import transport_on_ingress
from mas.runtime.schema.egress import EgressSymbol, EmitClientResponse, InvokeEngineIo, NoOp, RaiseBoundaryError
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.ingress import EngineIoReturn

logger = logging.getLogger(__name__)


def _ingress_hitl_skipped(q: QProduct, config: KernelConfig, event: EngineIoReturn) -> bool:
    """A result hold was already answered this turn, whether the flag or a plugin asked for it."""
    return bool(config.hitl_once_per_turn and q.hitl_results_approved_turn and event.response_kind == "TOOL_RESULT")


def commit_engine_io_return(
    q: QProduct,
    run: RunLedger,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
    evaluate,
    refused: bool = False,
) -> list[EgressSymbol]:
    """Accept an engine return into the ledger. ``refused``: the row stands for a result governance dropped."""
    inflight = pending_for_validate(q)
    if event.next_step == "TOOL_CALL" and not (event.tool_name or "").strip():
        q.dp = DpState.IDLE
        return [
            RaiseBoundaryError(
                code="MISSING_TOOL_NAME",
                recoverable=False,
                message="ENGINE returned TOOL_CALL without tool_name",
            )
        ]
    # A result that is not the newest id (siblings of a batch, a result released by a hold) goes in by id.
    late = bool(run.events) and event.correlation_id < run.events[-1].correlation_id
    run_append = run.append_inflight if inflight or late else run.append
    row = from_engine_return(event)
    if event.usage:
        from mas.runtime.state.accounting import record_usage

        record_usage(config, event.usage, event.pricing, cid=event.correlation_id)
    called = q.pending_tools_by_cid.get(event.correlation_id)
    if called is None and q.pending_tool_name and event.correlation_id == q.pending_engine_correlation_id:
        called = (q.pending_tool_name, q.pending_tool_args)  # the single call just sent (a batch has its own map)
    if called is not None and event.response_kind in {"TOOL_RESULT", "ERROR"}:
        # Name the call this result answers: results can arrive and be released in any order, and the
        # transcript binds a result to its tool call by this, not by position.
        row.tool_name, row.tool_arguments = called[0], dict(called[1])
    row.call_id = q.call_slots.get(event.correlation_id, "")
    row.placeholder = refused
    if config.policies is not None and row.tool_name and event.response_kind in {"TOOL_RESULT", "ERROR"}:
        # hook dp_scheduler.result: the tables learn what came back (a workflow moves on); no value is offered
        config.policies.offer(
            "dp_scheduler.result",
            {
                "op": "TOOL_RESULT",
                "tool": row.tool_name,
                "args": row.tool_arguments,
                "ok": event.response_kind == "TOOL_RESULT",
            },
        )
    run_append(row)
    if event.offered_tools is not None:
        q.offered_tools = tuple(event.offered_tools)
    if event.next_step == "TOOL_CALL":
        q.pending_tool_name = event.tool_name
        q.pending_tool_args = dict(event.tool_arguments)
    if event.next_step == "PARALLEL_TOOL_CALLS":
        q.parallel_tool_batch = [
            {"tool_name": spec.tool_name, "tool_arguments": dict(spec.tool_arguments)} for spec in event.parallel_tools
        ]
    q.session = session_on_done(q.session)
    q.memory = memory_on_ingress(q.memory)
    q.transport = transport_on_ingress(q.transport, response_kind=event.response_kind)
    if event.finish_reason in {"preempted", "replaced"}:
        q.model = model_on_preempt(q.model)
    elif q.model.value == "CALLING":
        q.model = model_on_ingress(q.model, response_kind=event.response_kind)
    if q.tool.value == "EXECUTING":
        q.tool = tool_on_ingress(q.tool, response_kind=event.response_kind)
    if inflight:
        dismiss_inflight(q, event.correlation_id)
        if q.inflight_correlation_ids:
            q.inflight_kind = "TOOL"
            q.dp = DpState.AWAITING_INGRESS
            return [NoOp()]
    q.inflight_kind = "NONE"
    q.pending_engine_correlation_id = 0
    q.pending_tools_by_cid.clear()
    q.call_slots.clear()
    if event.finish_reason == "preempted":
        # Decode stopped; the turn is not finished. M_model is IDLE so the
        # follow-up LLM_CALL after OperatorSteerReceived is a new CALLING.
        q.dp = DpState.CTX_BUILD
        apply_control_valid(q)
        coord_after_ingress(q)
        return [NoOp()]
    if event.finish_reason == "replaced":
        # Prefix discarded; a follow-up UserInputReceived starts a new turn.
        q.dp = DpState.IDLE
        q.ctx = ctx_on_abort(q.ctx)
        q.scheduled_egress = "NONE"
        apply_control_valid(q)
        coord_after_ingress(q)
        return [NoOp()]
    if q.queued_tools and event.response_kind != "TOOL_RESULT":
        q.queued_tools.clear()  # an error or a stop ends the one-at-a-time run
    q.dp = DpState.EVALUATING
    apply_control_valid(q)
    coord_after_ingress(q)
    stopped = stop_if_passed(q, run, config)
    if stopped is not None:
        q.queued_tools.clear()
        return stopped
    if q.queued_tools:
        from mas.runtime.kernel.parallel_tools import advance_tool_queue

        queued = advance_tool_queue(q, run, config)
        if queued is not None:
            return queued
    return evaluate(q, run, config=config)


def _ingress_envelope_context(
    q: QProduct,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
) -> EnvelopeContext:
    # q.tool.value flips EXECUTING -> DONE as soon as the FIRST result of an
    # inflight batch (multiple tool calls dispatched together) is committed
    # (see tool_on_ingress, called from commit_engine_io_return) — by the
    # time the 2nd/3rd result's own apply_engine_io_return call reads it,
    # it already reads "DONE", so this would wrongly resolve to "LLM_CALL"
    # for every result but the first. That breaks CONTRACT_END's
    # (correlation_id, op)-keyed lookup in ObservabilityOperator, silently
    # leaking those calls' frames on the call-frame stack forever (they never
    # get popped) — which then corrupts parent_call_id for every subsequent,
    # unrelated call on that stack. q.pending_tools_by_cid holds an entry per
    # correlation_id for every TOOL_CALL dispatched as part of a batch, and —
    # unlike q.tool — isn't cleared until the WHOLE batch is dismissed, so it
    # reliably answers "was THIS specific correlation_id a tool call" even
    # after an earlier sibling's ingress already moved q.tool off EXECUTING.
    # The wait registered for the cid names its op (a retried call has a new cid that is in no batch map).
    wait_op = next((w.op for w in q.outbound_waits if w.correlation_id == event.correlation_id), "NONE")
    is_tool_call = (
        wait_op == "TOOL_CALL"
        or event.correlation_id in q.pending_tools_by_cid
        or (wait_op == "NONE" and q.tool.value == "EXECUTING")
    )
    # Memory ops dispatch one at a time (no parallel-batch tracking needed the
    # way tool calls have q.pending_tools_by_cid), so q.memory's own in-flight
    # states are enough to tell a MEMORY_OP return apart from an LLM_CALL one.
    # Without this, a memory op's ingress return silently resolved to
    # "LLM_CALL", corrupting its (correlation_id, op)-keyed call_id lookup in
    # ObservabilityOperator (it would look for "MEMORY_OP" at open time but
    # "LLM_CALL" at close time — two different call_ids for the same call).
    is_memory_op = not is_tool_call and (wait_op == "MEMORY_OP" or q.memory.value in ("QUERYING", "WRITING"))
    scheduled_op = "TOOL_CALL" if is_tool_call else "MEMORY_OP" if is_memory_op else "LLM_CALL"
    tool_name = q.pending_tool_name
    tool_arguments = dict(q.pending_tool_args or {})
    by_cid = q.pending_tools_by_cid.get(event.correlation_id)
    if by_cid is not None:
        tool_name, tool_arguments = by_cid[0], dict(by_cid[1] or {})
    return EnvelopeContext(
        q=q,
        correlation_id=event.correlation_id,
        contract=contract_kind_for_op(scheduled_op),
        scheduled_op=scheduled_op,
        observability=get_bound_observability(),
        config=config,
        tool_name=tool_name,
        tool_arguments=tool_arguments,
        ingress_event=event,
        skip_hitl=_ingress_hitl_skipped(q, config, event),
    )


def apply_engine_io_return(
    q: QProduct,
    run: RunLedger,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
    evaluate,
) -> list[EgressSymbol]:
    if any(row.correlation_id == event.correlation_id for row in run.events):
        # The call was already answered in the ledger (a pause answered it as interrupted). The real result
        # comes too late: it is dropped, not appended, so the ledger never holds two rows for one call.
        logger.warning("late result for call %s dropped: the ledger already answered it", event.correlation_id)
        return [NoOp()]
    last_cid = run.events[-1].correlation_id if run.events else 0
    inflight = pending_for_validate(q)
    coord_before_ingress(q)
    env_ctx = _ingress_envelope_context(q, event, config=config)
    if not ingress_governance_valid(
        event,
        last_correlation_id=last_cid,
        pending_correlation_id=q.pending_engine_correlation_id,
        inflight_correlation_ids=inflight,
    ):
        apply_ingress_deny(q)
        close_envelope(env_ctx, error="INGRESS_DENIED")
        return [RaiseBoundaryError(code="INGRESS_DENIED", recoverable=True)]

    try:
        ingress_decision = run_ingress_validate_envelope(env_ctx)
    except Exception as exc:
        close_envelope(env_ctx, error="GOV_PLUGIN_ERROR")
        apply_gov_error(q)
        return [gov_plugin_boundary_error(exc)]
    action = ingress_decision.action
    control_on_result(q)
    control_on_egress_gov(q)

    if action == GovernanceAction.HITL:
        # Allocated, not peeked: another hold or call raised in the same step must not get the same id.
        cid = run.allocate_correlation_id()
        return emit_ingress_hitl_pause(q, cid=cid, event=event)

    if action == GovernanceAction.RETRY:
        if q.gov_retry_count >= config.max_gov_retries:
            end_turn(q)
            return [RaiseBoundaryError(code="INGRESS_RETRY_EXHAUSTED", recoverable=True)]
        q.gov_retry_count += 1
        # The failed call is answered (by its error): drop its wait, then ask again for the same kind of call.
        is_tool = env_ctx.scheduled_op == "TOOL_CALL"
        if is_tool:
            q.pending_tool_name, q.pending_tool_args = env_ctx.tool_name, dict(env_ctx.tool_arguments)
        dismiss_inflight(q, event.correlation_id)
        q.pending_tools_by_cid.pop(event.correlation_id, None)
        q.pending_call_id = q.call_slots.pop(event.correlation_id, "")  # the retried call keeps its slot
        q.scheduled_egress = "TOOL_CALL" if is_tool else "LLM_CALL"
        q.dp = DpState.EGRESS_PENDING
        q.inflight_kind = "NONE"
        q.model = model_on_abort(q.model) if q.model.value == "ERROR" else q.model
        q.tool = tool_on_abort(q.tool) if q.tool.value == "ERROR" else q.tool
        out = emit_scheduled_egress(q, run, config)
        if is_tool:
            for sym in out:
                if isinstance(sym, InvokeEngineIo) and sym.op == "TOOL_CALL":
                    q.pending_tools_by_cid[sym.correlation_id] = (env_ctx.tool_name, dict(env_ctx.tool_arguments))
        return out

    if action == GovernanceAction.BACKTRACK:
        apply_ingress_deny(q)
        return [
            RaiseBoundaryError(
                code="INGRESS_BACKTRACK",
                recoverable=True,
                message=ingress_decision.message or event.text,
            )
        ]

    if action == GovernanceAction.BLOCK:
        end_turn(q)
        code = ingress_decision.boundary_code or "INGRESS_GOV_BLOCK"
        msg = ingress_decision.message
        recoverable = ingress_decision.recoverable
        return [RaiseBoundaryError(code=code, recoverable=recoverable, message=msg)]

    if action == GovernanceAction.TERMINATE:
        apply_gov_terminate(q)
        return [RaiseBoundaryError(code="INGRESS_GOV_TERMINATE", recoverable=False)]

    if action == GovernanceAction.BLACKLIST:
        if env_ctx.scheduled_op == "TOOL_CALL" and env_ctx.tool_name not in q.tool_blacklist:
            q.tool_blacklist.append(env_ctx.tool_name)
        return _commit_skip(q, run, event, config=config, evaluate=evaluate)

    if action == GovernanceAction.SKIP:
        return _commit_skip(q, run, event, config=config, evaluate=evaluate)

    return commit_engine_io_return(q, run, event, config=config, evaluate=evaluate)


_MORE = frozenset({"TOOL_CALL", "PARALLEL_TOOL_CALLS", "LLM_CALL"})  # the turn would go on


def stop_if_passed(q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol] | None:
    """For every design pattern: a turn that passed its token (a send that ends it) is idle, so it makes no more
    model or tool call and stops as a normal stop. ``None`` when the turn goes on."""
    last = run.latest()
    if last is None or last.next_step not in _MORE or not turn_passed(str(config.agent_id or "")):
        return None
    q.dp = DpState.IDLE
    q.scheduled_egress = "NONE"
    return [EmitClientResponse(content=PASSED)]


def _commit_skip(
    q: QProduct,
    run: RunLedger,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
    evaluate,
) -> list[EgressSymbol]:
    """Skip an accepted return without leaking it, and without running a tool.

    A tool result keeps the original id with empty text so the tool machine
    finishes. A model reply that asked for a tool is stopped; it is not
    rewritten as a fake tool result (that would still schedule the tool).
    """
    if event.response_kind == "TOOL_RESULT":
        skipped = event.model_copy(update={"text": "", "response_kind": "TOOL_RESULT"})
        return commit_engine_io_return(q, run, skipped, config=config, evaluate=evaluate, refused=True)
    skipped = event.model_copy(
        update={
            "response_kind": "MODEL_TEXT",
            "next_step": "STOP",
            "tool_name": "",
            "parallel_tools": (),
        }
    )
    return commit_engine_io_return(q, run, skipped, config=config, evaluate=evaluate)
