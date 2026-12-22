#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A human answers a hold: the tables ``answer`` and ``skipped`` of ``kernel.yaml``, carried out.

The tables decide (which hold, what the answer does); the methods here are the steps they name, run in the order of
the row, and the words they send. See :mod:`egress_gate` for the base they share with the other carriers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from mas.runtime.kernel.bus import VerifyHitl
from mas.runtime.kernel.client_response import client_response_from_run
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.egress_gate import _YES, Flow, emit_scheduled_egress
from mas.runtime.kernel.ingress_step import commit_engine_io_return
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger, end_turn
from mas.runtime.kernel.types import HitlHold
from mas.runtime.machines.gov import gov_clear_hitl, gov_on_hitl_schedule
from mas.runtime.schema.egress import EgressSymbol, EmitHitlRequest
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlResolve

logger = logging.getLogger(__name__)

_ALLOW = {HitlResolveChoice.ALLOW, HitlResolveChoice.SCHEDULE}
_WORD = {HitlResolveChoice.BLOCK: "block", HitlResolveChoice.SKIP: "skip", HitlResolveChoice.TERMINATE: "terminate"}


def _operator_tool_text(*, blocked: bool, tool_ran: bool, tool_name: str, steering: str) -> str:
    if not blocked and steering:
        return steering
    verb = "blocked" if blocked else "skipped"
    base = f"Operator {verb} tool {'result for ' if tool_ran else ''}'{tool_name}' via HITL."
    if blocked and steering:
        return f"{base} {steering}"
    return base


def _modified_ingress_return(pending: EngineIoReturn, text: str, *, blocked: bool) -> EngineIoReturn:
    stop = blocked or pending.response_kind != "TOOL_RESULT"
    update: dict = {"text": text, "next_step": "STOP" if stop else "LLM_CALL"}
    if pending.response_kind != "TOOL_RESULT":
        update["response_kind"] = "MODEL_TEXT"
    return pending.model_copy(update=update)


def _denial(q: QProduct, run: RunLedger, text: str) -> list[EgressSymbol]:
    """BLOCK refuses the operation: no follow-up LLM call, the user sees the denial, the turn ends with its holds."""
    end_turn(q)
    return [client_response_from_run(run, fallback=text)]


def _strictness(answer: HitlResolve) -> int:
    """How much an answer refuses: an approval 0, a skip 1 (the call does not run, the turn goes on), the others 2
    (a block ends the turn, a terminate stops the session)."""
    if answer.resolution in _ALLOW:
        return 0
    return 1 if answer.resolution == HitlResolveChoice.SKIP else 2


class _Ans(Flow, events=("answer", "skipped", "deferred")):
    parked: EngineIoReturn | None = None
    text = when = ""

    def __init__(self, q: QProduct, run: RunLedger, config: KernelConfig, event: HitlResolve, hold: HitlHold | None):
        super().__init__(q, run, config)
        self.event, self.hold = event, hold

    def do_log_unanswerable(self) -> None:
        log_unanswerable_hitl(self.run, self.event.request_id, self.when)

    def do_warn_kept(self) -> None:
        """One answer per hold, as when running: the stricter wins, in either order (block over skip over approval), so
        a refusal given during the pause cannot be undone by a later, milder answer."""
        assert self.hold is not None
        logger.warning(
            "HITL request %s already has an answer (%s) while paused; ignoring %s",
            self.hold.request_id,
            self.hold.deferred["resolution"],
            self.event.resolution.value,
        )

    def do_defer(self) -> None:
        self.q.apply("holds", "defer", request_id=self.event.request_id, answer=self.event.model_dump(mode="json"))

    def _text(self, *, blocked: bool, tool_ran: bool) -> str:
        hold = self.hold
        assert hold is not None
        self.text = _operator_tool_text(
            blocked=blocked, tool_ran=tool_ran, tool_name=hold.tool_name or "tool", steering=self.event.steering_text
        )
        return self.text

    # --- a result parked ---------------------------------------------------------------------------------------

    def do_approve_result(self) -> None:
        assert self.hold is not None
        self.q.hitl_results_approved_turn = True
        self.parked = EngineIoReturn.model_validate(dict(self.hold.ingress_return))

    def do_deny_result(self) -> None:
        """The result is replaced by the operator's text. A block stops the turn (the denial is what the user sees)."""
        assert self.hold is not None
        pending = EngineIoReturn.model_validate(dict(self.hold.ingress_return))
        blocked = self.event.resolution == HitlResolveChoice.BLOCK
        self.parked = _modified_ingress_return(pending, self._text(blocked=blocked, tool_ran=True), blocked=blocked)
        if blocked:
            self.evaluate = lambda q, run, **_: _denial(q, run, self.text)

    def do_clear_waits(self) -> None:
        self.q.apply("calls", "clear_waits")  # a denial ends the turn: the calls still running go with it

    def do_commit_parked(self) -> None:
        assert self.parked is not None
        self.out.extend(
            commit_engine_io_return(self.q, self.run, self.parked, config=self.config, evaluate=self.evaluate)
        )

    # --- a call held ---------------------------------------------------------------------------------------------

    def do_release(self) -> None:
        assert self.hold is not None
        gov_clear_hitl(self.q, self.hold.request_id)

    def do_release_all(self) -> None:
        gov_clear_hitl(self.q)

    def do_verify(self) -> tuple[str, ...]:
        """An allow takes effect only if the governance plugin accepts it; a refusal turns it into a block."""
        hold, event = self.hold, self.event
        assert hold is not None
        pending = hold.pending_schedule
        context: dict = {"op": pending}
        if pending == "TOOL_CALL":
            context.update(tool=hold.tool_name, arguments=hold.tool_arguments)
        question = EmitHitlRequest(
            request_id=hold.request_id,
            question_type=HitlQuestionType(hold.question_type or HitlQuestionType.CONFIRM.value),
            pending_schedule=pending,
            context_data=context,
        )
        verdict = self.config.bus.ask(VerifyHitl(question, event))
        if verdict is not None:
            update = {
                "resolution": HitlResolveChoice.BLOCK,
                "operator_context": {**event.operator_context, "steering": verdict[2]},
            }
            self.event = event.model_copy(update=update)
        return ("answer", "call", "block" if verdict is not None else "verified", "yes", "yes")

    def do_held_call(self) -> None:
        """The held call is the one this answer is about, whatever the state was moved to since."""
        hold = self.hold
        assert hold is not None
        self.q.apply("calls", "pending_tool", name=hold.tool_name, args=hold.tool_arguments)

    def do_approve_call(self) -> None:
        q, hold = self.q, self.hold
        assert hold is not None
        q.scheduled_egress = hold.pending_schedule
        q.hitl_gov_override = True
        q.call_cid = hold.request_id  # the held call is judged again under its own id
        q.pending_call_id = hold.call_id
        if hold.pending_schedule == "TOOL_CALL":
            q.hitl_tools_approved_turn = True

    def do_rejudge(self) -> None:
        gov_on_hitl_schedule(self.q)
        self.out.extend(emit_scheduled_egress(self.q, self.run, self.config))

    def do_stop_answered(self) -> None:
        q = self.q
        q.ctrl = LifecycleState.STOPPED
        q.dp = DpState.IDLE
        q.scheduled_egress = "NONE"
        q.peer("terminated")

    def do_refuse_call(self) -> None:
        self.q.scheduled_egress = "NONE"
        self.q.peer("hold_denied")

    def _answer(self, *, blocked: bool) -> None:
        """The held call gets the operator's text as its result in the ledger."""
        hold, q = self.hold, self.q
        assert hold is not None
        q.hitl_block_committed, q.hitl_skip_committed = blocked, not blocked
        self.run.append_placeholder(
            cid=hold.request_id,
            text=self._text(blocked=blocked, tool_ran=False),
            next_step="STOP" if blocked else "LLM_CALL",
            tool_name=hold.tool_name,
            tool_arguments=hold.tool_arguments,
            call_id=hold.call_id,
        )

    def do_answer_block(self) -> None:
        self._answer(blocked=True)

    def do_answer_skip(self) -> tuple[str, ...]:
        self._answer(blocked=False)
        return ("skipped", _YES[bool(self.q.calls.queued)], _YES[bool(self.q.calls.waits)])

    def say_denial(self) -> None:
        self.out.append(client_response_from_run(self.run, fallback=self.text))


def log_unanswerable_hitl(run: RunLedger, request_id: int, when: str) -> None:
    """Report an answer that no pending request takes, and change nothing.

    An id the kernel has handed out (at or below the ledger's allocation mark) is a duplicate or a late answer to a
    request already resolved or abandoned: INFO. An id it never issued is a mistake of the sender: WARNING.
    """
    suffix = f" {when}" if when else ""
    if 0 < request_id <= run.allocated_high:
        logger.info("late or duplicate HITL answer for request %s%s (already resolved); ignored", request_id, suffix)
    else:
        logger.warning("HITL answer for unknown request %s%s (never issued); ignored", request_id, suffix)


def apply_hitl_resolve(
    q: QProduct,
    run: RunLedger,
    event: HitlResolve,
    *,
    config: KernelConfig,
    evaluate: Callable | None = None,
) -> list[EgressSymbol]:
    """Governance resolves HITL; DP stays AWAITING_INGRESS (waiting on tool chain)."""
    hold = q.holds.by_id.get(event.request_id)
    go = _Ans(q, run, config, event, hold)
    go.evaluate = evaluate
    resolution = event.resolution
    go.carry(
        "answer",
        "none" if hold is None else "result" if hold.is_ingress else "call",
        "allow" if resolution in _ALLOW else _WORD.get(resolution, "other"),
        _YES[hold is not None and hold.pending_schedule != "NONE"],
        _YES[evaluate is not None],
    )
    return go.out


def defer_hitl_answer(q: QProduct, run: RunLedger, answer: HitlResolve) -> None:
    """An answer came while paused: its hold keeps it, to be applied on resume (the table ``deferred``)."""
    hold = q.holds.by_id.get(answer.request_id)
    go = _Ans(q, run, None, answer, hold)  # type: ignore[arg-type]
    go.when = "while paused"
    kept = "none"
    if hold is not None and hold.deferred:
        kept = "stricter" if _strictness(answer) > _strictness(HitlResolve.model_validate(hold.deferred)) else "milder"
    go.carry("deferred", "none" if hold is None else "result" if hold.is_ingress else "call", kept)
