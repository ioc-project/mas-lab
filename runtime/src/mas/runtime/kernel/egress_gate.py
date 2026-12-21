#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governed egress dispatch: the tables ``egress``, ``verdict`` and ``send`` of ``kernel.yaml``, carried out.

The tables decide (which call is skipped, what each answer of governance does, what is sent); the methods here are
the steps they name (``do_<step>``), run in the order of the row, and the words they send (``say_<word>``). A step
never chooses between two ways to go on: when a choice is left it is a row.

:class:`Flow` holds what the carriers of ``egress_gate``, ``ingress_step``, ``hitl_step`` and ``parallel_tools``
have in common.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from mas.runtime.contracts.governance import EgressIntentView, apply_egress_modify
from mas.runtime.edge.envelope import (
    EnvelopeContext,
    close_envelope,
    contract_kind_for_op,
    run_egress_authorize_envelope,
)
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import OPS, YES, Carrier
from mas.runtime.kernel.coord_hook import coord
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.facts import listed
from mas.runtime.kernel.runtime_context import get_governance_observability
from mas.runtime.kernel.state import DpState, QProduct, RunLedger, ScheduledEgress
from mas.runtime.machines.gov import gov_enter_hitl_pending
from mas.runtime.schema.egress import EgressSymbol, NoOp, RaiseBoundaryError
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlQuestionType

#: The code an envelope closes with, by what governance answered (``denied``: nobody waits for the result).
CODES = {
    "failed": "GOV_PLUGIN_ERROR",
    "block": "GOV_BLOCK",
    "terminate": "GOV_TERMINATE",
    "retry": "GOV_RETRY",
    "skip": "SKIP",
    "blacklist": "BLACKLIST",
    "denied": "INGRESS_DENIED",
}


@dataclass
class AuthorizedEgress:
    """One call that passed the egress chokepoint and is not yet committed.

    Nothing outbound is registered for it. Either ``commit_egress`` turns it
    into an ``InvokeEngineIo`` with its wait, or ``abandon_egress`` closes its
    envelope. A batch holds these until every call has been decided, so an
    abort on a later call cannot strand an earlier one.
    """

    env_ctx: EnvelopeContext
    cid: int
    view: EgressIntentView
    decision: GovDecision
    call_id: str = ""


class Flow(Carrier, events=("started",)):
    """What the steps of one call, one result, one answer or one batch share: the state they work on, what governance
    answered, and the steps that end a turn, wait for the engine, go back to the pattern or start the next queued call.

    What a path does not reach keeps its value as a class attribute: building one costs only what it sets.
    """

    env_ctx: EnvelopeContext | None = None
    verdict = ""  # the word of governance's answer, a key of ``CODES``
    tool = ""  # the name of the tool the call or the result is about
    evaluate: Callable[..., list[EgressSymbol]] | None = None  # how the pattern evaluates, when a row asks for it
    started: list[EgressSymbol] | None = None
    then = "none"  # what follows when no queued call started (a row of ``started``): pattern, evaluate or none

    def do_close(self) -> None:
        assert self.env_ctx is not None
        close_envelope(self.env_ctx, error=CODES[self.verdict])

    def do_advance(self) -> tuple[str, ...]:
        """Start the next queued call (parallel off). A denied call is that call's result and the loop moves on; a
        human asked or an error that ends the turn is the answer, and the rest stay queued."""
        q = self.q
        self.started = None
        while (nxt := q.apply("calls", "queue_pop")) is not None:
            q.apply("calls", "pending_tool", name=str(nxt["tool_name"]), args=dict(nxt.get("tool_arguments") or {}))
            q.assign("pending_call_id", str(nxt.get("call_id") or ""))
            out = schedule_tool_egress(q, self.run, self.config)
            if any(not isinstance(sym, NoOp) for sym in out):
                self.started = out
                break
        return ("started", YES[self.started is not None], self.then)

    def do_evaluate(self) -> None:
        assert self.evaluate is not None
        self.out.extend(self.evaluate(self.q, self.run, config=self.config))

    def do_emit_scheduled(self) -> None:
        self.out.extend(emit_scheduled_egress(self.q, self.run, self.config))


class _Go(Flow, events=("egress", "verdict")):
    cid = 0
    call_id = reason = client_reason = ""
    approved = destructive = False
    decision: GovDecision | None = None
    authorized: AuthorizedEgress | None = None

    def __init__(self, q: QProduct, run: RunLedger, config: KernelConfig, op: ScheduledEgress) -> None:
        super().__init__(q, run, config)
        self.op = op

    @property
    def tool(self) -> str:  # type: ignore[override]
        return self.q.calls.tool_name

    def do_judge(self) -> tuple[str, ...]:
        q, config, op = self.q, self.config, self.op
        q.peer("chokepoint")
        coord("before_egress_governance", q)
        self.destructive = op == "TOOL_CALL" and config.gov_trigger_destructive
        hitl_override = bool(
            self.approved or (config.hitl_once_per_turn and q.facts.hitl_tools_approved_turn and op == "TOOL_CALL")
        )
        self.env_ctx = EnvelopeContext(
            q=q,
            correlation_id=self.cid,
            contract=contract_kind_for_op(op),
            scheduled_op=op,
            observability=get_governance_observability(),
            config=config,
            tool_name=q.calls.tool_name if op == "TOOL_CALL" else "",
            tool_arguments=dict(q.calls.tool_args) if op == "TOOL_CALL" else {},
            destructive=self.destructive,
            hitl_gov_override=hitl_override,
        )
        try:
            self.decision = run_egress_authorize_envelope(self.env_ctx)
        except Exception as exc:
            self.error, self.verdict = exc, "failed"
            return ("verdict", "failed", OPS.get(op, "llm"), "left")
        # Taken before the envelope is closed: closing it overwrites the reason.
        self.reason = self.env_ctx.gov_reason
        # The client is told only a ceiling's refusal; another plugin's reason stays in the governance event.
        self.client_reason = self.reason if self.env_ctx.gov_client_text else ""
        self.verdict = self.decision.value.lower()
        spent = self.verdict == "retry" and q.facts.gov_retry_count >= config.max_gov_retries
        return ("verdict", self.verdict, OPS.get(op, "llm"), "spent" if spent else "left")

    def do_open_hold(self) -> None:
        q, tool = self.q, self.op == "TOOL_CALL"
        gov_enter_hitl_pending(
            q,
            request_id=self.cid,
            pending_schedule=self.op,
            question_type=(HitlQuestionType.CONFIRM if tool else HitlQuestionType.MULTIPLE_CHOICE).value,
            tool_name=q.calls.tool_name if tool else "",
            tool_arguments=q.calls.tool_args if tool else None,
            call_id=self.call_id if tool else "",
        )

    def do_again(self) -> None:
        again = authorize_scheduled_egress(self.q, self.run, self.config)
        if isinstance(again, AuthorizedEgress):
            self.authorized = again
        else:
            self.out.extend(again)

    @property
    def blocked_text(self) -> str:
        return self.reason or f"Tool '{self.tool}' is not allowed."

    @property
    def policy_name(self) -> str:
        assert self.env_ctx is not None
        return self.env_ctx.policy_name or ""


def modified_egress(
    q: QProduct,
    op: ScheduledEgress,
    destructive: bool,
    cid: int,
    env_ctx: EnvelopeContext,
    decision: GovDecision,
    call_id: str,
) -> AuthorizedEgress:
    """The call as governance lets it leave (a ``modify`` answer may change it)."""
    view = EgressIntentView(
        op=op,
        destructive=destructive,
        correlation_id=cid,
        tool_name=q.calls.tool_name if op == "TOOL_CALL" else "",
        tool_arguments=dict(q.calls.tool_args) if op == "TOOL_CALL" else {},
        offered_tools=q.facts.offered_tools,
        running_spec=q.running_spec,
    )
    view = apply_egress_modify(view, GovernanceAction(decision.value))
    return AuthorizedEgress(env_ctx=env_ctx, cid=cid, view=view, decision=decision, call_id=call_id)


def request_tool(q: QProduct) -> None:
    """The pattern asks for a tool call: it is scheduled and waits for the chokepoint."""
    q.peer("tool_requested")
    q.scheduled_egress = "TOOL_CALL"
    q.dp = DpState.EGRESS_PENDING


def fail_governance(q: QProduct, exc: BaseException) -> RaiseBoundaryError:
    """A governance plugin raised: fail closed, as a block does (no engine I/O), but the governance peer and any call
    in flight land in ERROR, not at rest (the step ``gov_error``). The answer is the symbol the table says (the word
    ``gov_plugin_error``): a kernel error, not a Python raise. The driver does the same when an observer of a
    transition raises."""
    flow = Flow(q)
    flow.error = exc
    flow.perform("gov_error")
    flow.words["gov_plugin_error"](flow)
    return flow.out[0]  # type: ignore[return-value]


def schedule_tool_egress(q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
    """Agentic ACT → control REQUEST; run egress governance / HITL at chokepoint."""
    request_tool(q)
    return emit_scheduled_egress(q, run, config)


def emit_scheduled_egress(q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
    outcome = authorize_scheduled_egress(q, run, config)
    if isinstance(outcome, AuthorizedEgress):
        return commit_egress(q, outcome)
    return outcome


def authorize_scheduled_egress(
    q: QProduct, run: RunLedger, config: KernelConfig
) -> list[EgressSymbol] | AuthorizedEgress:
    """Run the chokepoint. A list is the final answer; ``AuthorizedEgress`` still needs a commit."""
    scheduled = q.scheduled_egress
    go = _Go(q, run, config, scheduled)
    go.carry(
        "egress",
        "none" if scheduled == "NONE" else "call",
        q.ctrl.name.lower(),
        OPS.get(scheduled, "llm"),
        YES[listed(q.facts.tool_blacklist, scheduled, q.calls.tool_name)],
        YES[scheduled == "TOOL_CALL" and q.facts.hitl_block_committed],
    )
    return go.authorized or go.out


def abandon_egress(authorized: AuthorizedEgress, *, error: str = "BATCH_ABORTED") -> None:
    """Close the envelope of a call that will not run, so start/end stay paired."""
    close_envelope(authorized.env_ctx, error=error)


class _Sent(Carrier, events=("send",)):
    def __init__(self, q: QProduct, authorized: AuthorizedEgress) -> None:
        super().__init__(q)
        self.authorized = authorized

    @property
    def kind(self) -> str:
        return "MODEL" if self.authorized.view.op == "LLM_CALL" else "TOOL"


def commit_egress(q: QProduct, authorized: AuthorizedEgress) -> list[EgressSymbol]:
    """Register the wait and emit the engine call for an authorized egress (the table ``send``)."""
    sent = _Sent(q, authorized)
    sent.carry("send", authorized.decision.value.lower())
    return sent.out
