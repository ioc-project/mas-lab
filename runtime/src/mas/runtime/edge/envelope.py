#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract-call envelopes — execute_contract_call and egress/ingress σ sequences."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Protocol

from mas.runtime.contracts.governance import EgressIntentView, IngressGovDecision, IngressIntentView
from mas.runtime.edge.bus import Failed, JudgeEgress, JudgeIngress
from mas.runtime.edge.gov_chain import count_if_admitted
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.envelope import (
    ContractKind,
    EnvelopeSymbol,
    resolve_egress_symbols,
    resolve_ingress_symbols,
)
from mas.runtime.schema.governance import GovernanceAction

if TYPE_CHECKING:
    from mas.runtime.driver.obs_tap import ObservabilityOperator
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.kernel.state import QProduct
    from mas.runtime.schema.ingress import EngineIoReturn
else:
    from mas.runtime.schema.ingress import EngineIoReturn

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LlmCallRequest:
    """What one LLM call sends, stamped on ENGINE_IO and so on ``llm_call_start``.

    The return (``llm_call_end``) never repeats these fields. ``offered_tools``
    is tool *names*; ``max_tokens`` is the cap actually sent and
    ``temperature`` the value actually sent (both ``None`` when unknown).
    """

    model: str = ""
    messages: list[Any] | None = None
    offered_tools: list[str] | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    # The reasoning effort requested (``spec.models[].reasoning.effort``), when one is.
    reasoning_effort: str | None = None

    def engine_io_fields(self) -> dict[str, Any]:
        """Keyword fields for ``record_engine_io``; unset fields are left out."""
        fields: dict[str, Any] = {
            "model": self.model or None,
            "messages": self.messages or None,
            "tools": self.offered_tools,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "reasoning_effort": self.reasoning_effort or None,
        }
        return {key: value for key, value in fields.items() if value is not None}


@dataclass
class EnvelopeContext:
    """Shared tape slice for one contract-call envelope."""

    q: QProduct
    correlation_id: int
    contract: ContractKind
    operation: str = "call"
    scheduled_op: str = "TOOL_CALL"
    observability: ObservabilityOperator | None = None
    config: KernelConfig | None = None
    tool_name: str = ""
    tool_arguments: dict[str, Any] = field(default_factory=dict)
    ingress_event: EngineIoReturn | None = None
    gov_decision: str = ""
    gov_reason: str = ""
    # The reason is a ceiling's refusal the client is told (a Verdict says so); any other reason stays in the event.
    gov_client_text: bool = False
    policy_name: str = "sample_governance"
    destructive: bool = False
    hitl_gov_override: bool = False
    # A result hold was already answered this turn: the chain must not stop on HITL.
    skip_hitl: bool = False
    # Set for LLM_CALL only; stamped on ENGINE_IO / llm_call_start.
    llm_request: LlmCallRequest | None = None


def close_envelope(
    ctx: EnvelopeContext,
    *,
    error: BaseException | str | None = None,
    enable_governance: bool | None = None,
) -> IngressGovDecision:
    """Run the ingress σ list so every opened envelope is paired.

    When *error* is set (or no engine return was recorded), the close is an
    ERROR observation so contract_start / tool_call_start still get an end.

    ``enable_governance=False`` still emits POST_EXECUTE and CONTRACT_END
    (the opened pair) without the ingress validate wrap — used when HITL
    was already approved this turn and must not run again.
    """
    if error is not None or ctx.ingress_event is None:
        ctx.ingress_event = EngineIoReturn(
            correlation_id=ctx.correlation_id,
            response_kind="ERROR",
            next_step="STOP",
            text=str(error) if error is not None else "envelope closed without an engine return",
        )
    try:
        return run_ingress_validate_envelope(ctx, enable_governance=enable_governance)
    except Exception:
        _logger.debug("close_envelope failed", exc_info=True)
        return IngressGovDecision(action=GovernanceAction.ALLOW)


def _sequence(
    ctx: EnvelopeContext,
    symbols: tuple[EnvelopeSymbol, ...],
    judged: EnvelopeSymbol,
    judge: Callable[[EnvelopeContext], Any],
) -> Any:
    """Step every envelope symbol, asking governance (``judge``) just before the symbol that stands for its answer.

    A failure of the judge does not skip the rest of the envelope (the records of the call stay paired): it is raised
    after the last symbol. Returns what the judge answered.
    """
    composer = get_product_composer(ctx.config)
    answer: Any = None
    failed: BaseException | None = None
    for symbol in symbols:
        if symbol is judged:
            try:
                answer = judge(ctx)
            except Exception as exc:
                _logger.debug("envelope judgement failed for %s", symbol.value, exc_info=True)
                failed = failed or exc
        composer.step(symbol, ctx)
    if failed is not None:
        raise failed
    return answer


def run_egress_authorize_envelope(ctx: EnvelopeContext) -> GovDecision:
    """Kernel egress chokepoint: obs⊗gov wrap + contract start + obs pre."""
    decision = _sequence(
        ctx, resolve_egress_symbols(**_envelope_flags(ctx)), EnvelopeSymbol.GOVERNANCE_AUTHORIZE, _evaluate_egress
    )
    if ctx.config is not None and not ctx.config.enable_governance:
        # No governance step ran, but the call is made: the kernel still counts it, and a ceiling of
        # the agent's own (spec.budget) is still asked.
        count_if_admitted(_egress_view(ctx), ctx.config)
    return GovDecision.ALLOW if decision is None else decision


def run_ingress_validate_envelope(
    ctx: EnvelopeContext,
    *,
    enable_governance: bool | None = None,
) -> IngressGovDecision:
    """Kernel ingress chokepoint: obs post + contract end + obs⊗gov validate wrap."""
    flags = _envelope_flags(ctx)
    if enable_governance is not None:
        flags["enable_governance"] = enable_governance
    decision = _sequence(ctx, resolve_ingress_symbols(**flags), EnvelopeSymbol.GOVERNANCE_VALIDATE, _evaluate_ingress)
    return IngressGovDecision(action=GovernanceAction.ALLOW) if decision is None else decision


def run_contract_execute_obs(ctx: EnvelopeContext) -> None:
    """Emit CONTRACT_EXECUTE σ (driver invoked engine; obs records boundary)."""
    try:
        get_product_composer(ctx.config).step(EnvelopeSymbol.CONTRACT_EXECUTE, ctx)
    except Exception:
        _logger.debug("CONTRACT_EXECUTE step failed", exc_info=True)


def _envelope_flags(ctx: EnvelopeContext) -> dict[str, bool]:
    cfg = ctx.config
    return {
        "enable_governance": True if cfg is None else cfg.enable_governance,
        "enable_envelope_observability": True if cfg is None else cfg.enable_envelope_observability,
    }


def _egress_view(ctx: EnvelopeContext) -> EgressIntentView:
    return EgressIntentView(
        op=ctx.scheduled_op,  # type: ignore[arg-type]
        destructive=ctx.destructive,
        correlation_id=ctx.correlation_id,
        tool_name=ctx.tool_name,
        tool_arguments=ctx.tool_arguments,
        offered_tools=getattr(ctx.q, "offered_tools", None),
        running_spec=getattr(ctx.q, "running_spec", None),
    )


def _evaluate_egress(ctx: EnvelopeContext) -> GovDecision:
    assert ctx.config is not None
    if not ctx.config.enable_governance:
        ctx.gov_reason = "governance disabled for this run"
        ctx.gov_decision = GovDecision.ALLOW.value
        return GovDecision.ALLOW
    answer = ctx.config.bus.ask(JudgeEgress(_egress_view(ctx), ctx.hitl_gov_override))
    if isinstance(answer, Failed):
        raise answer.error
    decision, ctx.policy_name, ctx.gov_reason = answer
    ctx.gov_client_text = getattr(answer, "client_text", False)
    ctx.gov_decision = decision.value
    _notify_decision_snapshot(ctx, hook="egress", decision=decision.value)
    return decision


def _evaluate_ingress(ctx: EnvelopeContext) -> IngressGovDecision:
    assert ctx.config is not None
    if not ctx.config.enable_governance:
        ctx.gov_reason = "governance disabled for this run"
        ctx.gov_decision = GovernanceAction.ALLOW.value
        return IngressGovDecision(action=GovernanceAction.ALLOW)
    assert ctx.ingress_event is not None
    ev = ctx.ingress_event
    view = IngressIntentView(
        response_kind=ev.response_kind,
        error_text=ev.text,
        retry_count=ctx.q.gov_retry_count,
        max_retries=ctx.config.max_gov_retries,
        failure_class=getattr(ev, "failure_class", "") or "",
        failure_code=getattr(ev, "failure_code", "") or "",
    )
    decision = ctx.config.bus.ask(JudgeIngress(view, ctx.skip_hitl))
    if isinstance(decision, Failed):
        raise decision.error
    # Every ingress plugin always populates message; this generic fallback
    # only matters for a custom third-party plugin that doesn't.
    ctx.gov_reason = decision.message or f"{decision.action.value} (no reason supplied by ingress plugin)"
    ctx.gov_decision = decision.action.value
    _notify_decision_snapshot(ctx, hook="ingress", decision=decision.action.value)
    return decision


def _notify_decision_snapshot(ctx: EnvelopeContext, *, hook: str, decision: str) -> None:
    """Snapshot at the governance chokepoint — not every Mealy tick.

    The authorize/validate verdict is the counterfactual cut: world-touch
    either happens or it does not. Internal EVALUATING loops are not
    independently reversible.
    """
    cfg = ctx.config
    hook_fn = getattr(cfg, "on_decision_snapshot", None) if cfg is not None else None
    if not callable(hook_fn):
        return
    hook_fn(
        hook=hook,
        decision=decision,
        correlation_id=ctx.correlation_id,
        op=ctx.scheduled_op,
        tool_name=ctx.tool_name,
    )


def contract_kind_for_op(op: str) -> ContractKind:
    if op == "LLM_CALL":
        return ContractKind.MODEL
    if op == "MEMORY_OP":
        return ContractKind.MEMORY
    if op == "TRANSPORT_MSG":
        return ContractKind.TRANSPORT
    return ContractKind.TOOL


# ── Guarded product composer (M_obs ⊗ M_gov ⊗ M_capability) ─────────────


class MealyEnvelopeMachine(Protocol):
    machine_id: str
    reacts: frozenset[EnvelopeSymbol] | None  # the symbols it steps on (None: every one)

    def step(self, symbol: EnvelopeSymbol, ctx: EnvelopeContext) -> None: ...


@dataclass
class GuardedProductComposer:
    """Synchronous product: every machine steps on the same input symbol (or holds)."""

    machines: list[MealyEnvelopeMachine] = field(default_factory=list)
    _by_symbol: dict[EnvelopeSymbol, tuple[MealyEnvelopeMachine, ...]] = field(default_factory=dict, repr=False)

    def step(self, symbol: EnvelopeSymbol, ctx: EnvelopeContext) -> None:
        """Every machine that reacts to ``symbol`` (its ``reacts``; none named: all) steps on it, in order.

        The machines of a symbol are picked once (the first time it is stepped): the list is not changed after."""
        machines = self._by_symbol.get(symbol)
        if machines is None:
            machines = self._by_symbol[symbol] = tuple(
                m for m in self.machines if (reacts := getattr(m, "reacts", None)) is None or symbol in reacts
            )
        for machine in machines:
            try:
                machine.step(symbol, ctx)
            except Exception:
                _logger.debug(
                    "envelope machine %s failed on %s",
                    getattr(machine, "machine_id", type(machine).__name__),
                    symbol.value,
                    exc_info=True,
                )

    def run(self, symbols: tuple[EnvelopeSymbol, ...], ctx: EnvelopeContext) -> None:
        for symbol in symbols:
            self.step(symbol, ctx)


_composers: dict[tuple[bool, bool], GuardedProductComposer] = {}


def get_product_composer(config: KernelConfig | None = None) -> GuardedProductComposer:
    """Product M_obs ⊗ M_gov ⊗ M_capability — summands omitted when profile disables them."""
    enable_gov = True if config is None else config.enable_governance
    enable_obs = True if config is None else config.enable_envelope_observability
    key = (enable_gov, enable_obs)
    if key not in _composers:
        from mas.runtime.machines.capability_envelope import CapabilityEnvelopeMachine
        from mas.runtime.machines.gov_envelope import GovEnvelopeMachine
        from mas.runtime.machines.obs_envelope import ObsEnvelopeMachine

        machines: list[MealyEnvelopeMachine] = []
        if enable_obs:
            machines.append(ObsEnvelopeMachine())
        if enable_gov:
            machines.append(GovEnvelopeMachine())
        machines.append(CapabilityEnvelopeMachine())
        _composers[key] = GuardedProductComposer(machines=machines)
    return _composers[key]
