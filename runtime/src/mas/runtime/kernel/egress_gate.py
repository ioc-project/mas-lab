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

from mas.runtime.boundary.gov.policy import EgressIntentView, apply_egress_modify
from mas.runtime.boundary.gov.telemetry import get_bound_observability
from mas.runtime.boundary.hitl.presentation import enrich_hitl_request
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import Carrier
from mas.runtime.kernel.coord_hook import coord
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.envelope import (
    EnvelopeContext,
    close_envelope,
    contract_kind_for_op,
    run_egress_authorize_envelope,
)
from mas.runtime.kernel.facts import listed
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger, ScheduledEgress, end_turn
from mas.runtime.machines.gov import gov_enter_hitl_pending
from mas.runtime.schema.egress import EgressSymbol, EmitHitlRequest, InvokeEngineIo, NoOp, RaiseBoundaryError
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice

_OP = {"LLM_CALL": "llm", "TOOL_CALL": "tool", "MEMORY_OP": "memory", "TRANSPORT_MSG": "transport"}
_YES = {True: "yes", False: "no"}
_CTRL = {state: state.name.lower() for state in LifecycleState}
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
    error: BaseException | None = None
    tool = ""  # the name of the tool the call or the result is about
    evaluate: Callable[..., list[EgressSymbol]] | None = None  # how the pattern evaluates, when a row asks for it
    started: list[EgressSymbol] | None = None
    then = "none"  # what follows when no queued call started (a row of ``started``): pattern, evaluate or none

    def do_close(self) -> None:
        assert self.env_ctx is not None
        close_envelope(self.env_ctx, error=CODES[self.verdict])

    def do_gov_error(self) -> None:
        fail_governance(self.q)

    def do_stop_session(self) -> None:
        self.q.ctrl = LifecycleState.STOPPED
        end_turn(self.q)

    def do_blacklist_tool(self) -> None:
        self.q.apply("facts", "blacklist", tool=self.tool)

    def do_end_turn(self) -> None:
        end_turn(self.q)

    def do_hold_posture(self) -> None:
        """A call is held for a human: the dp waits on ingress, nothing is scheduled, the tool waits on governance."""
        q = self.q
        q.dp = DpState.AWAITING_INGRESS
        q.scheduled_egress = "NONE"
        q.peer("egress_held")

    def do_await_ingress(self) -> None:
        self.q.dp = DpState.AWAITING_INGRESS

    def do_to_pattern(self) -> None:
        """No call runs: the denials are on the ledger and the pattern evaluates them next. A pattern with a model
        loop asks its model (a denial row says ``LLM_CALL``); a deterministic one decides from the results."""
        q = self.q
        q.apply("calls", "pending_tool", name="", args={})
        q.scheduled_egress = "NONE"
        q.dp = DpState.EVALUATING

    def do_advance(self) -> tuple[str, ...]:
        """Start the next queued call (parallel off). A denied call is that call's result and the loop moves on; a
        human asked or an error that ends the turn is the answer, and the rest stay queued."""
        q = self.q
        self.started = None
        while (nxt := q.apply("calls", "queue_pop")) is not None:
            q.apply("calls", "pending_tool", name=str(nxt["tool_name"]), args=dict(nxt.get("tool_arguments") or {}))
            q.pending_call_id = str(nxt.get("call_id") or "")
            out = schedule_tool_egress(q, self.run, self.config)
            if any(not isinstance(sym, NoOp) for sym in out):
                self.started = out
                break
        return ("started", _YES[self.started is not None], self.then)

    def do_evaluate(self) -> None:
        assert self.evaluate is not None
        self.out.extend(self.evaluate(self.q, self.run, config=self.config))

    def say_started(self) -> None:
        self.out.extend(self.started or ())

    def say_gov_plugin_error(self) -> None:
        assert self.error is not None
        self.out.append(gov_plugin_error(self.error))

    def ask(
        self, request_id: int, question: str, kind: HitlQuestionType, actions: list, pending: str, data: dict
    ) -> None:
        """Send a request to the human: what is asked, the answers offered, what the answer is about."""
        self.out.append(
            enrich_hitl_request(
                EmitHitlRequest(
                    request_id=request_id,
                    question_type=kind,
                    question=question,
                    choices=[a.value.title() for a in actions],
                    pending_schedule=pending,  # type: ignore[arg-type]
                    offered_actions=actions,
                    context_data=data,
                ),
                q=self.q,
            )
        )


class _Go(Flow, events=("egress", "verdict")):
    cid = 0
    call_id = reason = ""
    approved = destructive = False
    decision: GovDecision | None = None
    authorized: AuthorizedEgress | None = None

    def __init__(self, q: QProduct, run: RunLedger, config: KernelConfig, op: ScheduledEgress) -> None:
        super().__init__(q, run, config)
        self.op = op

    @property
    def tool(self) -> str:  # type: ignore[override]
        return self.q.calls.tool_name

    def do_end_turn_keep_holds(self) -> None:
        # No egress while paused or stopped: drop the call and leave the kernel idle (pending holds stay).
        end_turn(self.q, keep_holds=True)

    def do_claim(self) -> None:
        q = self.q
        # A human approval covers the call it was asked for: take it now, so a path
        # that returns before the commit cannot leave it for the next call.
        self.approved = bool(q.apply("facts", "take", field="hitl_gov_override"))
        # The id of this call if it was judged before (held, or retried); likewise taken now.
        call_cid = q.apply("facts", "take", field="call_cid")
        self.call_id = q.apply("calls", "take_call_id")
        # The call's id, fixed here so that every path that answers it (skip, block, run) answers under it.
        self.cid = call_cid or self.run.allocate_correlation_id()

    def _refuse(self, text: str, next_step: str, peer: str) -> None:
        """The call does not run: its answer in the ledger says so, and the pattern evaluates next."""
        q = self.q
        q.scheduled_egress = "NONE"
        q.peer(peer)
        self.run.append_placeholder(
            cid=self.cid,
            text=text,
            next_step=next_step,
            call_id=self.call_id,
            tool_name=q.calls.tool_name,
            tool_arguments=q.calls.tool_args,
        )
        q.dp = DpState.EVALUATING

    def do_skip(self) -> None:
        self._refuse("", "STOP", "call_skipped")

    def do_skip_after_block(self) -> None:
        self._refuse("Tool call suppressed after operator HITL block.", "STOP", "call_skipped")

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
            observability=get_bound_observability(),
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
            return ("verdict", "failed", _OP.get(op, "llm"), "left")
        # Taken before the envelope is closed: closing it overwrites the reason.
        self.reason = self.env_ctx.gov_reason
        self.verdict = self.decision.value.lower()
        spent = self.verdict == "retry" and q.facts.gov_retry_count >= config.max_gov_retries
        return ("verdict", self.verdict, _OP.get(op, "llm"), "spent" if spent else "left")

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
        self.do_hold_posture()
        coord("on_egress_hitl", q)

    def do_terminate_reason(self) -> None:
        # The client is told only a ceiling's refusal; another plugin's reason stays in the governance event.
        from mas.runtime.boundary.gov.plugin import admission_refusal

        if admission_refusal(self.config, self.op, self.cid) != self.reason:
            self.reason = ""

    def do_coord_blocked(self) -> None:
        coord("on_egress_blocked", self.q)

    def do_record_blocked(self) -> None:
        """Write the denial as this tool's result: the model is asked again after it (or the rest of the batch)."""
        self._refuse(self.reason or f"Tool '{self.tool}' is not allowed.", "LLM_CALL", "call_denied")

    def do_apply_block(self) -> None:
        q = self.q
        q.dp = DpState.IDLE
        q.scheduled_egress = "NONE"
        q.peer("gov_block")

    def do_count_retry(self) -> None:
        q = self.q
        q.apply("facts", "retried")
        q.dp = DpState.EGRESS_PENDING
        # The same call goes through the chokepoint again under the same id, so a plugin that counts calls counts
        # it once, and a human approval already given still covers it. Bounded: the retries of the row end it.
        q.call_cid = self.cid
        q.pending_call_id = self.call_id
        q.hitl_gov_override = self.approved

    def do_again(self) -> None:
        again = authorize_scheduled_egress(self.q, self.run, self.config)
        if isinstance(again, AuthorizedEgress):
            self.authorized = again
        else:
            self.out.extend(again)

    def do_modify(self) -> None:
        q, op = self.q, self.op
        assert self.env_ctx is not None and self.decision is not None
        view = EgressIntentView(
            op=op,
            destructive=self.destructive,
            correlation_id=self.cid,
            tool_name=q.calls.tool_name if op == "TOOL_CALL" else "",
            tool_arguments=dict(q.calls.tool_args) if op == "TOOL_CALL" else {},
            offered_tools=q.facts.offered_tools,
            running_spec=q.running_spec,
        )
        view = apply_egress_modify(view, GovernanceAction(self.decision.value))
        self.authorized = AuthorizedEgress(
            env_ctx=self.env_ctx, cid=self.cid, view=view, decision=self.decision, call_id=self.call_id
        )

    def say_ask_tool(self) -> None:
        confirm = [HitlResolveChoice.ALLOW, HitlResolveChoice.BLOCK, HitlResolveChoice.SKIP]
        data = {"op": self.op, "tool": self.tool, "arguments": dict(self.q.calls.tool_args)}
        self.ask(self.cid, "Approve tool call?", HitlQuestionType.CONFIRM, confirm, self.op, data)

    def say_ask_op(self) -> None:
        choices = [HitlResolveChoice.ALLOW, HitlResolveChoice.BLOCK, HitlResolveChoice.TERMINATE]
        data = {"op": self.op, "destructive": self.destructive}
        self.ask(self.cid, f"Approve {self.op}?", HitlQuestionType.MULTIPLE_CHOICE, choices, self.op, data)

    def say_gov_block(self) -> None:
        assert self.env_ctx is not None
        self.out.append(
            RaiseBoundaryError(
                code="GOV_BLOCK",
                recoverable=True,
                message=self.reason or f"Tool '{self.tool}' is not allowed.",
                policy_name=self.env_ctx.policy_name or "",
            )
        )

    def say_gov_terminate(self) -> None:
        assert self.env_ctx is not None
        self.out.append(
            RaiseBoundaryError(
                code="GOV_TERMINATE", recoverable=False, message=self.reason, policy_name=self.env_ctx.policy_name or ""
            )
        )

    def say_retry_exhausted(self) -> None:
        self.out.append(RaiseBoundaryError(code="GOV_RETRY_EXHAUSTED", recoverable=True))

    def say_authorized(self) -> None:
        """The call may leave: ``authorized`` (set by ``modify``) is the answer."""


def request_tool(q: QProduct) -> None:
    """The pattern asks for a tool call: it is scheduled and waits for the chokepoint."""
    q.peer("tool_requested")
    q.scheduled_egress = "TOOL_CALL"
    q.dp = DpState.EGRESS_PENDING


def fail_governance(q: QProduct) -> None:
    """A governance plugin raised: fail closed, as a block does (no engine I/O), but the governance peer and any call
    in flight land in ERROR, not at rest. The driver does the same when an observer of a transition raises."""
    q.peer("gov_failed")
    q.dp = DpState.IDLE
    q.scheduled_egress = "NONE"
    q.apply("calls", "clear_waits")
    coord("on_gov_error", q)


def gov_plugin_error(exc: BaseException) -> RaiseBoundaryError:
    """The symbol for a governance plugin that raised: a kernel error, not a Python raise."""
    return RaiseBoundaryError(code="GOV_PLUGIN_ERROR", recoverable=False, message=str(exc) or type(exc).__name__)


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
        _CTRL[q.ctrl],
        _OP.get(scheduled, "llm"),
        _YES[listed(q.facts.tool_blacklist, scheduled, q.calls.tool_name)],
        _YES[scheduled == "TOOL_CALL" and q.facts.hitl_block_committed],
    )
    return go.authorized or go.out


def abandon_egress(authorized: AuthorizedEgress, *, error: str = "BATCH_ABORTED") -> None:
    """Close the envelope of a call that will not run, so start/end stay paired."""
    close_envelope(authorized.env_ctx, error=error)


class _Sent(Carrier, events=("send",)):
    def __init__(self, q: QProduct, authorized: AuthorizedEgress) -> None:
        super().__init__(q)
        self.authorized = authorized

    def do_send(self) -> None:
        """The call leaves and its wait is registered."""
        q, a = self.q, self.authorized
        q.dp = DpState.AWAITING_INGRESS
        q.scheduled_egress = "NONE"
        q.peer("call_sent", op=a.view.op)
        kind = "MODEL" if a.view.op == "LLM_CALL" else "TOOL"
        q.apply("calls", "sent", cid=a.cid, kind=kind, op=a.view.op, call_id=a.call_id)
        coord("after_egress_allowed", q)

    def say_invoke(self) -> None:
        a = self.authorized
        self.out.append(InvokeEngineIo(correlation_id=a.cid, op=a.view.op, destructive=a.view.destructive))  # type: ignore[arg-type]


def commit_egress(q: QProduct, authorized: AuthorizedEgress) -> list[EgressSymbol]:
    """Register the wait and emit the engine call for an authorized egress (the table ``send``)."""
    sent = _Sent(q, authorized)
    sent.carry("send", authorized.decision.value.lower())
    return sent.out
