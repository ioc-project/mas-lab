#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance contract: the plugin protocols (egress, ingress, admission, the check of a HITL answer), the views a
plugin judges, the transition filter and the transition a plugin is told about."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import EmitHitlRequest
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.ingress import HitlResolve

if TYPE_CHECKING:
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.kernel.state import QProduct
    from mas.runtime.schema.egress import EgressSymbol
    from mas.runtime.schema.ingress import IngressSymbol


@dataclass(frozen=True)
class IngressIntentView:
    """Engine return at ingress chokepoint (τ not yet appended)."""

    response_kind: str
    error_text: str = ""
    retry_count: int = 0
    max_retries: int = 0
    failure_class: str = ""
    failure_code: str = ""


@dataclass(frozen=True)
class IngressGovDecision:
    """Governance plugin output — kernel maps to coupling, not Mealy recovery arcs."""

    action: GovernanceAction
    boundary_code: str = ""
    message: str = ""
    recoverable: bool = True
    chain: Literal["stop", "continue"] = "stop"


class IngressGovernancePlugin(Protocol):
    """Evaluate engine ingress at chokepoint (errors are signals, not embedded recovery δ)."""

    plugin_id: str

    def evaluate_ingress(self, intent: IngressIntentView, *, config: KernelConfig) -> IngressGovDecision: ...


@dataclass(frozen=True)
class EgressIntentView:
    op: str
    destructive: bool
    correlation_id: int
    tool_name: str = ""
    tool_arguments: dict | None = None
    # Names in the OpenAI ``tools`` array of the LLM call that produced this
    # TOOL_CALL. None = not recorded (fall back to spec.tools). () = recorded
    # as an empty offer — the model was given no tools this call.
    offered_tools: tuple[str, ...] | None = None
    # The running spec this call runs under. None outside a managed session: the declared spec is all there is.
    running_spec: dict | None = None
    # A human approved this very call. A chain reads a HITL hold as ALLOW for the plugin that raised it
    # and still applies every other verdict (deny, RETRY, MODIFY, LOG) as if there were no approval.
    hitl_approved: bool = False


def apply_egress_modify(intent: EgressIntentView, action: GovernanceAction) -> EgressIntentView:
    """Downgrade a MODIFY-decided intent to non-destructive; a no-op for any
    other action or an already-non-destructive intent."""
    if action == GovernanceAction.MODIFY and intent.destructive:
        return EgressIntentView(op=intent.op, destructive=False, correlation_id=intent.correlation_id)
    return intent


@dataclass(frozen=True)
class GovTransitionFilter:
    """When empty, matches all transitions on the declared hook.

    Used two ways: ``matches_ingress`` gates an ingress
    plugin's participation in the governance decision chain (against the
    narrower ``IngressIntentView`` used to *decide*);
    ``matches`` gates a governance plugin's ``on_transition`` subscription
    against the full ``GovTransition`` stream (see
    ``mas.runtime.driver.driver.KernelDriver._notify_governance``) — a
    plugin declares one or more of these via a ``transition_filters()``
    method to receive only the transitions it cares about, instead of
    filtering everything itself inside ``on_transition``.
    """

    hook: Literal["ingress", "egress"] = "ingress"
    kind: tuple[str, ...] = ()  # symbol.kind — "USER_INPUT_RECEIVED", …
    response_kind: tuple[str, ...] = ()
    op: tuple[str, ...] = ()
    destructive: bool | None = None
    machine: tuple[str, ...] = ()  # M_model, M_tool, …

    @classmethod
    def from_dict(cls, raw: dict) -> GovTransitionFilter:
        hook = str(raw.get("hook") or "ingress")
        if hook not in {"ingress", "egress"}:
            hook = "ingress"

        def _tuple(key: str) -> tuple[str, ...]:
            val = raw.get(key)
            if val is None:
                return ()
            if isinstance(val, str):
                return (val,)
            if isinstance(val, list):
                return tuple(str(x) for x in val)
            return ()

        destructive = raw.get("destructive")
        return cls(
            hook=hook,  # type: ignore[arg-type]
            kind=_tuple("kind"),
            response_kind=_tuple("response_kind"),
            op=_tuple("op"),
            machine=_tuple("machine"),
            destructive=bool(destructive) if destructive is not None else None,
        )

    def matches_ingress(self, intent: IngressIntentView) -> bool:
        if self.hook != "ingress":
            return False
        if self.response_kind and intent.response_kind not in self.response_kind:
            return False
        return True

    def matches(self, t: "GovTransition") -> bool:
        """Gate a governance plugin's on_transition subscription."""
        if t.hook != self.hook:
            return False
        if self.kind and t.kind not in self.kind:
            return False
        if self.op and t.op not in self.op:
            return False
        if self.response_kind and t.response_kind not in self.response_kind:
            return False
        if self.destructive is not None and t.destructive != self.destructive:
            return False
        if self.machine and t.machine not in self.machine:
            return False
        return True


GovHook = Literal["ingress", "egress"]


@dataclass(frozen=True)
class GovTransition:
    """One ingress or egress symbol, with everything relevant to governance.

    hook
        "egress" — the driver is about to send *symbol* out (e.g. a tool
        call about to execute, an LLM call about to be invoked). "ingress"
        — *symbol* is something arriving back in (a user prompt, an engine
        return, a HITL resolution).  "before a tool call" is
        hook="egress", op="TOOL_CALL"; "after a tool call" is
        hook="ingress", response_kind="TOOL_RESULT".
    kind
        The symbol's own discriminator (``symbol.kind.value`` — e.g.
        "USER_INPUT_RECEIVED", "INVOKE_ENGINE_IO", "ENGINE_IO_RETURN").
    op / response_kind
        Only populated where the symbol carries them: ``op`` for an
        egress ``InvokeEngineIo`` ("TOOL_CALL"/"LLM_CALL"/"MEMORY_OP"/
        "TRANSPORT_MSG"); ``response_kind`` for an ingress
        ``EngineIoReturn`` ("TOOL_RESULT"/"MODEL_TEXT"/"ERROR"). Empty
        string when not applicable to this symbol.
    machine
        Owning Mealy machine for this step (``M_tool``, ``M_model``,
        ``M_memory``, ``M_gov``, ``execution_engine``, …) — same
        vocabulary as ``GovTransitionFilter.machine``.
    session_id
        One id for the whole run (shared across every agent in a
        multi-agent MAS when observability wires it — see
        ``KernelDriver.session_id``; otherwise a fresh id per driver).
    task_id
        One id per input prompt — every transition produced while the
        driver is processing one ``UserInputReceived`` (that turn's LLM
        calls, tool calls, tool results, …) shares this same value, up to
        the next ``UserInputReceived``. See
        ``mas.runtime.schema.ingress.UserInputReceived.task_id``.
    agent_spec
        ``manifest["spec"]`` for the agent this transition belongs to —
        the agent's own declared tools/context/models, for a plugin that
        needs to reason about what the agent is *supposed* to be able to
        do, not just what's happening live. None if unavailable (e.g. a
        KernelConfig built without going through spec parsing).
    q_state
        Snapshot of the live product-automaton state at this step —
        same shape as ``ObservabilityOperator.record_ingress``'s
        ``product`` payload (``dp``, ``ctx``, ``model``, ``tool``,
        ``gov``, ``scheduled_egress``).
    attributes
        Every field the symbol itself carries (text, destructive, …), as a
        plain dict — nothing redacted, unlike observability's
        ``TransitionEvent.attributes``. For an egress TOOL_CALL specifically,
        also includes ``tool_name``/``tool_arguments`` resolved from kernel
        state — ``InvokeEngineIo`` itself doesn't carry them.
    """

    hook: GovHook
    symbol: "IngressSymbol | EgressSymbol"
    kind: str
    op: str
    response_kind: str
    machine: str
    correlation_id: int
    destructive: bool
    agent_id: str
    session_id: str
    task_id: str
    agent_spec: dict[str, Any] | None
    q_state: dict[str, Any]
    attributes: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


def _machine_for(hook: GovHook, symbol: Any) -> str:
    if hook == "egress":
        op = getattr(symbol, "op", "")
        if op == "TOOL_CALL":
            return "M_tool"
        if op == "MEMORY_OP":
            return "M_memory"
        if op == "LLM_CALL":
            return "M_model"
        return "M_dp"
    if isinstance(symbol, HitlResolve):
        return "M_gov"
    response_kind = getattr(symbol, "response_kind", "")
    if response_kind == "TOOL_RESULT":
        return "M_tool"
    if response_kind in ("MODEL_TEXT", "ERROR"):
        return "M_model"
    return "execution_engine"


def _q_state(q: "QProduct | None") -> dict[str, Any]:
    if q is None:
        return {}
    return {
        "dp": q.dp.value,
        "ctx": q.ctx.value,
        "model": q.model.value,
        "tool": q.tool.value,
        "gov": q.gov_state,
        "scheduled_egress": q.scheduled_egress,
    }


def _tool_call_attributes(symbol: Any, q: "QProduct | None") -> dict[str, Any]:
    """Resolve tool_name/tool_arguments for an egress TOOL_CALL InvokeEngineIo.

    InvokeEngineIo itself doesn't carry them — the driver resolves them from
    kernel state the same way at dispatch time (see driver.py's
    _dispatch_engine_batch: pending_tools_by_cid keyed by correlation_id,
    falling back to the single shared pending_tool_name/args for the
    non-parallel case). Governance sees this at the same point in the loop,
    before that dispatch, so the same resolution applies here.
    """
    if q is None or getattr(symbol, "op", "") != "TOOL_CALL":
        return {}
    correlation_id = getattr(symbol, "correlation_id", 0)
    by_cid = q.pending_tools_by_cid.get(correlation_id)
    name, args = by_cid if by_cid is not None else (q.pending_tool_name, q.pending_tool_args)
    if not name:
        return {}
    return {"tool_name": name, "tool_arguments": dict(args or {})}


def _tool_result_attributes(symbol: Any, q: "QProduct | None") -> dict[str, Any]:
    """Name the tool behind an ingress TOOL_RESULT EngineIoReturn.

    The return carries the result, not which tool produced it. Kernel state
    still holds the pending call at this point (governance runs before the
    transition commits the result), resolved as in ``_tool_call_attributes``.
    """
    if q is None or getattr(symbol, "response_kind", "") != "TOOL_RESULT":
        return {}
    correlation_id = getattr(symbol, "correlation_id", 0)
    by_cid = q.pending_tools_by_cid.get(correlation_id)
    name, args = by_cid if by_cid is not None else (q.pending_tool_name, q.pending_tool_args)
    if not name:
        return {}
    return {"tool_name": name, "tool_arguments": dict(args or {})}


def build_gov_transition(
    hook: GovHook,
    symbol: "IngressSymbol | EgressSymbol",
    *,
    q: "QProduct | None" = None,
    agent_id: str = "agent",
    session_id: str = "",
    task_id: str = "",
    agent_spec: dict[str, Any] | None = None,
) -> GovTransition:
    """Build a :class:`GovTransition` from one raw driver symbol."""
    attributes: dict[str, Any] = (
        symbol.model_dump(mode="json", exclude={"provider_state"}) if hasattr(symbol, "model_dump") else {}
    )
    if hook == "egress":
        attributes.update(_tool_call_attributes(symbol, q))
    else:
        attributes.update(_tool_result_attributes(symbol, q))
    return GovTransition(
        hook=hook,
        symbol=symbol,
        kind=symbol.kind.value,
        op=getattr(symbol, "op", ""),
        response_kind=getattr(symbol, "response_kind", ""),
        machine=_machine_for(hook, symbol),
        correlation_id=getattr(symbol, "correlation_id", 0),
        destructive=bool(getattr(symbol, "destructive", False)),
        agent_id=agent_id,
        session_id=session_id,
        task_id=task_id,
        agent_spec=agent_spec,
        q_state=_q_state(q),
        attributes=attributes,
    )


# (decision, policy_name, human-readable reason), computed together so the reason can never describe a different
# decision than the one returned alongside it.
EgressDecision = tuple[GovDecision, str, str]


class GovernancePlugin(Protocol):
    """Evaluate egress at chokepoint (policy/HITL rules live in plugins, not in M_tool/M_dp)."""

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> EgressDecision: ...


@runtime_checkable
class AdmissionPolicy(Protocol):
    """Optional hook of a governance plugin that holds a ceiling on calls.

    The kernel counts admitted calls; a plugin that holds a ceiling says whether one more call is
    over it, without running the chain. The kernel asks it for engine-internal LLM calls (the
    history summarizer, a retry after a truncated answer), which never pass the chokepoint, and
    before it counts a call, so that a refused call is not counted.

    Return the reason text when the call is over the ceiling, ``None`` otherwise. ``cid`` is the
    correlation id of a call the kernel already judged (a call counted under that id is not over),
    or ``None`` for an engine-internal call. ``internal`` is True for such a call.
    """

    def admission_refusal(
        self, op: str, cid: int | None, *, config: KernelConfig, internal: bool = False
    ) -> str | None: ...


class HitlResolveVerifier(Protocol):
    """Optional second hook: check a HITL answer before an ALLOW takes effect.

    A plugin that asked for a hold (``HITL``) may also want to check the answer
    (a signature, a token in ``resolve.operator_context``). It implements
    ``evaluate_hitl_resolve``; a plugin without it has no opinion.

    Return ``None`` for no opinion (or ``ALLOW``). Any deny verdict
    (``BLOCK``, ``SKIP``, ``TERMINATE``, ``BLACKLIST``) refuses the ALLOW and
    the kernel applies ``BLOCK`` instead. The reason must not carry the answer
    or any secret: it is written to the tool result and the trace.
    """

    def evaluate_hitl_resolve(self, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None: ...
