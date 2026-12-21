#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A human answers a hold: the tables ``answer`` and ``skipped`` of ``kernel.yaml``, carried out.

The tables decide (which hold, what the answer does); the methods here are the steps they name, run in the order of
the row, and the words they send. See :mod:`egress_gate` for the base they share with the other carriers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from mas.runtime.edge.bus import VerifyHitl
from mas.runtime.kernel.client_response import client_response_from_run
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import YES
from mas.runtime.kernel.egress_gate import Flow
from mas.runtime.kernel.ingress_step import commit_engine_io_return
from mas.runtime.kernel.state import QProduct, RunLedger, end_turn
from mas.runtime.kernel.types import HitlHold
from mas.runtime.machines.gov import gov_first_hold_id
from mas.runtime.schema.egress import EgressSymbol, EmitHitlRequest
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlApprove, HitlResolve

logger = logging.getLogger(__name__)

_ALLOW = {HitlResolveChoice.ALLOW, HitlResolveChoice.SCHEDULE}
_WORD = {HitlResolveChoice.BLOCK: "block", HitlResolveChoice.SKIP: "skip", HitlResolveChoice.TERMINATE: "terminate"}


def operator_text(blocked: bool, tool_ran: bool, tool_name: str, steering: str) -> str:
    """What the model reads in place of the result of a call the operator blocked or skipped (the steering, if any)."""
    if not blocked and steering:
        return steering
    verb = "blocked" if blocked else "skipped"
    base = f"Operator {verb} tool {'result for ' if tool_ran else ''}'{tool_name}' via HITL."
    if blocked and steering:
        return f"{base} {steering}"
    return base


def denied_return(pending: EngineIoReturn, text: str, blocked: bool) -> EngineIoReturn:
    """The parked result, replaced by the operator's text: a block stops the turn, a skip goes on."""
    stop = blocked or pending.response_kind != "TOOL_RESULT"
    update: dict = {"text": text, "next_step": "STOP" if stop else "LLM_CALL"}
    if pending.response_kind != "TOOL_RESULT":
        update["response_kind"] = "MODEL_TEXT"
    return pending.model_copy(update=update)


def denying(text: str) -> Callable[..., list[EgressSymbol]]:
    """What evaluates after a block of a parked result: no follow-up LLM call, the user sees the denial, the turn ends
    with its holds."""

    def evaluate(q: QProduct, run: RunLedger, **_: object) -> list[EgressSymbol]:
        end_turn(q)
        return [client_response_from_run(run, fallback=text)]

    return evaluate


def denial_response(run: RunLedger, text: str) -> EgressSymbol:
    """What the client is told of a call the operator blocked: the ledger's answer, else the operator's text."""
    return client_response_from_run(run, fallback=text)


def deferred_resolution(hold: HitlHold) -> str:
    """The resolution a hold already keeps from a paused kernel."""
    return str(hold.deferred["resolution"])


def _strictness(answer: HitlResolve) -> int:
    """How much an answer refuses: an approval 0, a skip 1 (the call does not run, the turn goes on), the others 2
    (a block ends the turn, a terminate stops the session)."""
    if answer.resolution in _ALLOW:
        return 0
    return 1 if answer.resolution == HitlResolveChoice.SKIP else 2


class _Ans(Flow, events=("answer", "skipped", "deferred")):
    parked: EngineIoReturn | None = None
    when = ""

    def __init__(self, q: QProduct, run: RunLedger, config: KernelConfig, event: HitlResolve, hold: HitlHold | None):
        super().__init__(q, run, config)
        self.event, self.hold = event, hold

    def do_log_unanswerable(self) -> None:
        log_unanswerable_hitl(self.run, self.event.request_id, self.when)

    # --- a result parked ---------------------------------------------------------------------------------------

    def do_commit_parked(self) -> None:
        assert self.parked is not None
        self.out.extend(
            commit_engine_io_return(self.q, self.run, self.parked, config=self.config, evaluate=self.evaluate)
        )

    # --- a call held ---------------------------------------------------------------------------------------------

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


def parked_return(hold: HitlHold) -> EngineIoReturn:
    """The result a hold keeps for the human's answer."""
    return EngineIoReturn.model_validate(dict(hold.ingress_return))


def dump_answer(answer: HitlResolve) -> dict:
    return answer.model_dump(mode="json")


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
        YES[hold is not None and hold.pending_schedule != "NONE"],
        YES[evaluate is not None],
    )
    return go.out


def as_resolve(q: QProduct, event: HitlResolve | HitlApprove) -> HitlResolve:
    """The answer for a request. A bare approval names none: it answers the one request pending (the row ``route``
    takes it only then: with several, approving "the oldest" could approve a call nobody looked at)."""
    if isinstance(event, HitlResolve):
        return event
    return HitlResolve(request_id=gov_first_hold_id(q), resolution=HitlResolveChoice.SCHEDULE)


def defer_hitl_answer(q: QProduct, run: RunLedger, answer: HitlResolve) -> None:
    """An answer came while paused: its hold keeps it, to be applied on resume (the table ``deferred``)."""
    hold = q.holds.by_id.get(answer.request_id)
    go = _Ans(q, run, None, answer, hold)  # type: ignore[arg-type]
    go.when = "while paused"
    kept = "none"
    if hold is not None and hold.deferred:
        kept = "stricter" if _strictness(answer) > _strictness(HitlResolve.model_validate(hold.deferred)) else "milder"
    go.carry("deferred", "none" if hold is None else "result" if hold.is_ingress else "call", kept)
