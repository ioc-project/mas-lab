#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Apply ingress-side governance before τ append: the tables ``ingress``, ``checked``, ``judged``, ``accept``,
``settle`` and ``passed`` of ``kernel.yaml``, carried out.

The tables decide (is the result late, who is it for, what does each answer of governance do, what follows a result);
the methods here are the steps they name (``do_<step>``), run in the order of the row, and the words they send
(``say_<word>``). A step never
chooses between two ways to go on: when a choice is left it is a row.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from mas.runtime.boundary.gov.ingress_plugin import IngressGovDecision
from mas.runtime.boundary.gov.telemetry import get_bound_observability
from mas.runtime.boundary.hitl.presentation import tool_result_hitl_context
from mas.runtime.boundary.ingress_validate import ingress_governance_valid
from mas.runtime.boundary.turn_end import PASSED, turn_passed
from mas.runtime.kernel.bus import AccountUsage, PolicyOffer
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coord_hook import coord
from mas.runtime.kernel.egress_gate import Flow, emit_scheduled_egress
from mas.runtime.kernel.envelope import (
    EnvelopeContext,
    contract_kind_for_op,
    run_ingress_validate_envelope,
)
from mas.runtime.kernel.run_event import from_engine_return
from mas.runtime.kernel.state import DpState, QProduct, RunLedger
from mas.runtime.schema.egress import (
    EgressSymbol,
    EmitClientResponse,
    InvokeEngineIo,
    RaiseBoundaryError,
)
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn

logger = logging.getLogger(__name__)

_YES = {True: "yes", False: "no"}
_OP = {"TOOL_CALL": "tool", "MEMORY_OP": "memory"}
_ACTION = {
    GovernanceAction.HITL: "hitl",
    GovernanceAction.RETRY: "retry",
    GovernanceAction.BACKTRACK: "backtrack",
    GovernanceAction.BLOCK: "block",
    GovernanceAction.TERMINATE: "terminate",
    GovernanceAction.BLACKLIST: "blacklist",
    GovernanceAction.SKIP: "skip",
}
_FINISH = {"preempted": "preempted", "replaced": "replaced"}


class _In(Flow, events=("ingress", "checked", "judged", "accept", "settle", "passed")):
    """What the steps of one result share, besides the chokepoint: the result and the mark of a refused one."""

    inflight: list[int] = []  # replaced, never changed in place
    last_cid = cid = 0
    decision: IngressGovDecision | None = None
    tool_name = ""
    stopped: list[EgressSymbol] | None = None
    then = "evaluate"

    def __init__(
        self, q: QProduct, run: RunLedger, config: KernelConfig, evaluate: Callable[..., Any], event: Any, refused: bool
    ) -> None:
        super().__init__(q, run, config)
        self.evaluate, self.event, self.refused = evaluate, event, refused

    @property
    def tool(self) -> str:  # type: ignore[override]
        assert self.env_ctx is not None
        return self.env_ctx.tool_name

    def do_warn_late(self) -> None:
        # The call was already answered in the ledger (a pause answered it as interrupted). The real result comes too
        # late: it is dropped, not appended, so the ledger never holds two rows for one call.
        logger.warning("late result for call %s dropped: the ledger already answers it", self.event.correlation_id)

    def do_prepare(self) -> None:
        q, run = self.q, self.run
        self.last_cid = run.events[-1].correlation_id if run.events else 0
        self.inflight = q.calls.ids()
        coord("before_ingress_governance", q)
        self.env_ctx = _ingress_envelope_context(q, self.event, config=self.config)

    def do_check(self) -> tuple[str, ...]:
        valid = ingress_governance_valid(
            self.event,
            last_correlation_id=self.last_cid,
            pending_correlation_id=self.q.calls.pending_cid,
            inflight_correlation_ids=self.inflight,
        )
        if not valid:
            self.verdict = "denied"
        return ("checked", _YES[bool(valid)])

    def do_apply_deny(self) -> None:
        q = self.q
        q.dp = DpState.IDLE
        q.scheduled_egress = "NONE"
        q.peer("ingress_denied")
        q.apply("calls", "clear_waits")

    def do_judge(self) -> tuple[str, ...]:
        q, event, env_ctx = self.q, self.event, self.env_ctx
        assert env_ctx is not None
        op = _OP.get(env_ctx.scheduled_op, "llm")
        kind = "tool_result" if event.response_kind == "TOOL_RESULT" else "other"
        try:
            self.decision = run_ingress_validate_envelope(env_ctx)
        except Exception as exc:
            self.error, self.verdict = exc, "failed"
            return ("judged", "failed", op, "left", kind)
        q.peer("result_checked")
        action = self.verdict = _ACTION.get(self.decision.action, "allow")
        spent = action == "retry" and q.facts.gov_retry_count >= self.config.max_gov_retries
        return ("judged", action, op, "spent" if spent else "left", kind)

    def do_open_result_hold(self) -> None:
        q, event = self.q, self.event
        # Allocated, not peeked: another hold or call raised in the same step must not get the same id.
        self.cid = self.run.allocate_correlation_id()
        from mas.runtime.machines.gov import gov_enter_hitl_pending

        # The result of a batch call names its own tool; the last pending name is only right for a single call.
        by_cid = q.calls.by_cid.get(event.correlation_id)
        self.tool_name = by_cid[0] if by_cid is not None else q.calls.tool_name
        gov_enter_hitl_pending(
            q,
            request_id=self.cid,
            pending_schedule="NONE",
            question_type=HitlQuestionType.CONFIRM.value,
            tool_name=self.tool_name,
            ingress_return=event.model_dump(mode="json"),
        )

    def do_count_retry(self) -> None:
        self.q.apply("facts", "retried")

    def do_queue_tool(self) -> None:
        assert self.env_ctx is not None
        self.q.apply("calls", "pending_tool", name=self.env_ctx.tool_name, args=self.env_ctx.tool_arguments)

    def do_release_call(self) -> None:
        # The failed call is answered (by its error): drop its wait, then ask again for the same kind of call.
        q, cid = self.q, self.event.correlation_id
        q.apply("calls", "dismiss", cid=cid)
        q.apply("calls", "unbind", cid=cid)
        q.apply("calls", "take_slot", cid=cid)  # the retried call keeps its slot

    def _reschedule(self, op: str) -> None:
        q = self.q
        q.scheduled_egress = op  # type: ignore[assignment]
        q.dp = DpState.EGRESS_PENDING
        q.peer("retried")
        self.out.extend(emit_scheduled_egress(q, self.run, self.config))

    def do_reschedule_tool(self) -> None:
        self._reschedule("TOOL_CALL")

    def do_reschedule_llm(self) -> None:
        self._reschedule("LLM_CALL")

    def do_bind_tool(self) -> None:
        assert self.env_ctx is not None
        for sym in self.out:
            if isinstance(sym, InvokeEngineIo) and sym.op == "TOOL_CALL":
                self.q.apply(
                    "calls",
                    "bind",
                    cid=sym.correlation_id,
                    name=self.env_ctx.tool_name,
                    args=self.env_ctx.tool_arguments,
                )

    def do_refuse_result(self) -> None:
        """A tool result keeps the original id with empty text so the tool machine finishes."""
        self.event = self.event.model_copy(update={"text": "", "response_kind": "TOOL_RESULT"})
        self.refused = True

    def do_replace_reply(self) -> None:
        """A model reply that asked for a tool is stopped; it is not rewritten as a fake tool result (that would still
        schedule the tool)."""
        self.event = self.event.model_copy(
            update={"response_kind": "MODEL_TEXT", "next_step": "STOP", "tool_name": "", "parallel_tools": ()}
        )

    def do_commit(self) -> None:
        self.out.extend(
            commit_engine_io_return(
                self.q, self.run, self.event, config=self.config, evaluate=self.evaluate, refused=self.refused
            )
        )

    def do_idle(self) -> None:
        self.q.dp = DpState.IDLE

    def do_record(self) -> None:
        q, run, event, config = self.q, self.run, self.event, self.config
        # A result that is not the newest id (siblings of a batch, a result released by a hold) goes in by id.
        late = bool(run.events) and event.correlation_id < run.events[-1].correlation_id
        run_append = run.append_inflight if self.inflight or late else run.append
        if event.usage:
            config.bus.ask(AccountUsage(event.usage, event.pricing, event.correlation_id))
        calls = q.calls
        called = calls.by_cid.get(event.correlation_id)
        if called is None and calls.tool_name and event.correlation_id == calls.pending_cid:
            called = (calls.tool_name, calls.tool_args)  # the single call just sent (a batch has its own map)
        # Name the call this result answers: results can arrive and be released in any order, and the transcript
        # binds a result to its tool call by this, not by position.
        row = from_engine_return(
            event,
            called=called if event.response_kind in {"TOOL_RESULT", "ERROR"} else None,
            call_id=calls.slots.get(event.correlation_id, ""),
            placeholder=self.refused,
        )
        if config.policies is not None and row.tool_name and event.response_kind in {"TOOL_RESULT", "ERROR"}:
            # hook dp_scheduler.result: the tables learn what came back (a workflow moves on); no value is offered
            config.bus.ask(
                PolicyOffer(
                    "dp_scheduler.result",
                    {
                        "op": "TOOL_RESULT",
                        "tool": row.tool_name,
                        "args": row.tool_arguments,
                        "ok": event.response_kind == "TOOL_RESULT",
                    },
                )
            )
        run_append(row)
        if event.offered_tools is not None:
            q.offered_tools = tuple(event.offered_tools)
        if event.next_step == "TOOL_CALL":
            q.apply("calls", "pending_tool", name=event.tool_name, args=event.tool_arguments)
        if event.next_step == "PARALLEL_TOOL_CALLS":
            q.parallel_tool_batch = [
                {"tool_name": spec.tool_name, "tool_arguments": dict(spec.tool_arguments)}
                for spec in event.parallel_tools
            ]
        q.peer("ingress", kind=event.response_kind, preempt=event.finish_reason in {"preempted", "replaced"})

    def do_dismiss(self) -> None:
        self.q.apply("calls", "dismiss", cid=self.event.correlation_id)

    def do_settle(self) -> tuple[str, ...]:
        q, event = self.q, self.event
        return (
            "settle",
            _YES[bool(self.inflight) and bool(q.calls.waits)],
            _FINISH.get(event.finish_reason or "", "done"),
            "tool_result" if event.response_kind == "TOOL_RESULT" else "other",
            _YES[bool(q.calls.queued)],
        )

    def do_peer_waiting(self) -> None:
        self.q.peer("waiting_tool")

    def do_none_in_flight(self) -> None:
        q = self.q
        q.peer("none_in_flight")
        q.pending_engine_correlation_id = 0
        q.apply("calls", "forget_batch")

    def do_to_ctx_build(self) -> None:
        # Decode stopped; the turn is not finished. M_model is IDLE so the follow-up LLM_CALL after
        # OperatorSteerReceived is a new CALLING.
        self.q.dp = DpState.CTX_BUILD

    def do_to_idle(self) -> None:
        # Prefix discarded; a follow-up UserInputReceived starts a new turn.
        q = self.q
        q.dp = DpState.IDLE
        q.peer("ctx_aborted")
        q.scheduled_egress = "NONE"

    def do_clear_queue(self) -> None:
        self.q.apply("calls", "queue_clear")  # an error or a stop ends the one-at-a-time run

    def do_evaluating(self) -> None:
        self.q.dp = DpState.EVALUATING

    def do_valid(self) -> None:
        self.q.peer("valid")
        coord("after_ingress_allowed", self.q)

    def do_check_passed(self) -> tuple[str, ...]:
        self.stopped = stop_if_passed(self.q, self.run, self.config)
        return ("passed", _YES[self.stopped is not None], _YES[bool(self.q.calls.queued)])

    def say_ask_result(self) -> None:
        actions = [HitlResolveChoice.ALLOW, HitlResolveChoice.BLOCK, HitlResolveChoice.SKIP]
        # User-facing "context"; kernel commits to working memory on ALLOW/steer.
        ctx = tool_result_hitl_context(self.q, self.event, tool_name=self.tool_name)
        self.ask(self.cid, "Include tool result in context?", HitlQuestionType.CONFIRM, actions, "NONE", ctx)

    def say_ingress_denied(self) -> None:
        self.out.append(RaiseBoundaryError(code="INGRESS_DENIED", recoverable=True))

    def say_retry_exhausted(self) -> None:
        self.out.append(RaiseBoundaryError(code="INGRESS_RETRY_EXHAUSTED", recoverable=True))

    def say_backtrack(self) -> None:
        assert self.decision is not None
        self.out.append(
            RaiseBoundaryError(
                code="INGRESS_BACKTRACK", recoverable=True, message=self.decision.message or self.event.text
            )
        )

    def say_block(self) -> None:
        d = self.decision
        assert d is not None
        self.out.append(
            RaiseBoundaryError(
                code=d.boundary_code or "INGRESS_GOV_BLOCK", recoverable=d.recoverable, message=d.message
            )
        )

    def say_terminate(self) -> None:
        self.out.append(RaiseBoundaryError(code="INGRESS_GOV_TERMINATE", recoverable=False))

    def say_missing_tool_name(self) -> None:
        self.out.append(
            RaiseBoundaryError(
                code="MISSING_TOOL_NAME", recoverable=False, message="ENGINE returned TOOL_CALL without tool_name"
            )
        )

    def say_passed(self) -> None:
        assert self.stopped is not None
        self.out.extend(self.stopped)


def _ingress_hitl_skipped(q: QProduct, config: KernelConfig, event: EngineIoReturn) -> bool:
    """A result hold was already answered this turn, whether the flag or a plugin asked for it."""
    return bool(
        config.hitl_once_per_turn and q.facts.hitl_results_approved_turn and event.response_kind == "TOOL_RESULT"
    )


def commit_engine_io_return(
    q: QProduct,
    run: RunLedger,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
    evaluate,
    refused: bool = False,
) -> list[EgressSymbol]:
    """Accept an engine return into the ledger (the table ``accept``). ``refused``: the row stands for a result
    governance dropped."""
    go = _In(q, run, config, evaluate, event, refused)
    go.inflight = q.calls.ids()
    unnamed = event.next_step == "TOOL_CALL" and not (event.tool_name or "").strip()
    go.carry("accept", _YES[unnamed], _YES[bool(go.inflight)])
    return go.out


def _ingress_envelope_context(
    q: QProduct,
    event: EngineIoReturn,
    *,
    config: KernelConfig,
) -> EnvelopeContext:
    # A result is a tool call's when the wait registered for its cid says so (a retried call has a new cid that is in no
    # batch map), when the cid is in a batch map, or (no wait) when q.tool is still EXECUTING. Not q.tool alone: it
    # flips to DONE at the FIRST result of a batch, so the 2nd and 3rd would resolve to "LLM_CALL", CONTRACT_END's
    # (correlation_id, op) lookup would miss and the frames of those calls would stay on the observer's stack for good,
    # corrupting the parent of every later call. The batch map is only cleared when the WHOLE batch is dismissed.
    wait_op = q.calls.op_of(event.correlation_id)
    is_tool_call = (
        wait_op == "TOOL_CALL"
        or event.correlation_id in q.calls.by_cid
        or (wait_op == "NONE" and q.tool.value == "EXECUTING")
    )
    # A memory op dispatches one at a time, so q.memory's in-flight states tell it from an LLM_CALL return (else it
    # would open as "MEMORY_OP" and close as "LLM_CALL": two call ids for one call in the observer).
    is_memory_op = not is_tool_call and (wait_op == "MEMORY_OP" or q.memory.value in ("QUERYING", "WRITING"))
    scheduled_op = "TOOL_CALL" if is_tool_call else "MEMORY_OP" if is_memory_op else "LLM_CALL"
    tool_name = q.calls.tool_name
    tool_arguments = dict(q.calls.tool_args)
    by_cid = q.calls.by_cid.get(event.correlation_id)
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
    late = any(row.correlation_id == event.correlation_id for row in run.events)
    go = _In(q, run, config, evaluate, event, False)
    go.carry("ingress", _YES[late])
    return go.out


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
