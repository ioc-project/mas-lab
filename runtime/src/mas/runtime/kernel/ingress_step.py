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

from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.contracts.turn_end import PASSED, turn_passed
from mas.runtime.edge.bus import AccountUsage, PolicyOffer
from mas.runtime.edge.envelope import (
    EnvelopeContext,
    contract_kind_for_op,
    run_ingress_validate_envelope,
)
from mas.runtime.edge.ingress_validate import ingress_governance_valid
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import OPS, YES
from mas.runtime.kernel.egress_gate import Flow
from mas.runtime.kernel.runtime_context import get_governance_observability
from mas.runtime.kernel.state import DpState, QProduct, RunEvent, RunLedger
from mas.runtime.schema.egress import (
    EgressSymbol,
    EmitClientResponse,
    InvokeEngineIo,
)
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlQuestionType
from mas.runtime.schema.ingress import EngineIoReturn

logger = logging.getLogger(__name__)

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
    row: RunEvent  # the row a result makes (the step ``record`` leaves it)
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

    def do_judge(self) -> tuple[str, ...]:
        q, event, env_ctx = self.q, self.event, self.env_ctx
        assert env_ctx is not None
        op = OPS.get(env_ctx.scheduled_op, "llm")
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

    def do_commit(self) -> None:
        self.out.extend(
            commit_engine_io_return(
                self.q, self.run, self.event, config=self.config, evaluate=self.evaluate, refused=self.refused
            )
        )

    def do_account_usage(self) -> None:
        event = self.event
        if event.usage:
            self.config.bus.ask(AccountUsage(event.usage, event.pricing, event.correlation_id))

    def do_offer_result(self) -> None:
        """hook dp_scheduler.result: the tables learn what came back (a workflow moves on); no value is offered."""
        event, row = self.event, self.row
        if self.config.policies is not None and row.tool_name and event.response_kind in {"TOOL_RESULT", "ERROR"}:
            facts = {
                "op": "TOOL_RESULT",
                "tool": row.tool_name,
                "args": row.tool_arguments,
                "ok": event.response_kind == "TOOL_RESULT",
            }
            for stamp in event.cache_events:  # the route that ran the call, and the table that chose it
                if stamp.get("layer") == "route":
                    facts["route"], facts["route_table"] = stamp.get("route", ""), stamp.get("version", "")
            self.config.bus.ask(PolicyOffer("dp_scheduler.result", facts))

    def do_check_passed(self) -> tuple[str, ...]:
        self.stopped = stop_if_passed(self.q, self.run, self.config)
        return ("passed", YES[self.stopped is not None], YES[bool(self.q.calls.queued)])


def newest_cid(run: RunLedger) -> int:
    return run.events[-1].correlation_id if run.events else 0


def call_ids(q: QProduct) -> list[int]:
    return q.calls.ids()


def result_is_expected(event: EngineIoReturn, last_cid: int, q: QProduct, inflight: list[int]) -> bool:
    """Does anybody wait for this result (the id is one the kernel waits for, or the newest answered one)."""
    return bool(
        ingress_governance_valid(
            event,
            last_correlation_id=last_cid,
            pending_correlation_id=q.calls.pending_cid,
            inflight_correlation_ids=inflight,
        )
    )


def settle_key(q: QProduct, event: EngineIoReturn, inflight: list[int]) -> tuple[str, ...]:
    """The facts of the row ``settle``: what follows a recorded result."""
    return (
        "settle",
        YES[bool(inflight) and bool(q.calls.waits)],
        _FINISH.get(event.finish_reason or "", "done"),
        "tool_result" if event.response_kind == "TOOL_RESULT" else "other",
        YES[bool(q.calls.queued)],
    )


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
    go.carry("accept", YES[unnamed], YES[bool(go.inflight)])
    return go.out


def ingress_context(
    q: QProduct,
    event: EngineIoReturn,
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
        observability=get_governance_observability(),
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
    go.carry("ingress", YES[late])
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
