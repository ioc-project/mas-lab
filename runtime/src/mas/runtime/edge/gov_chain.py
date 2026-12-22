#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance plugin chains: how the verdicts of several plugins combine (deny, then hold, then log, then allow), the
ceilings the plugins hold, the first-match chain of ingress plugins, and the check of a HITL answer. Plain functions
of a kernel configuration: the kernel, the edge and the libraries call them; the driver's E-GOV executor and the
judge are in ``mas.runtime.driver.executors.gov``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from mas.runtime.contracts.governance import (
    AdmissionPolicy,
    EgressDecision,
    EgressIntentView,
    GovernancePlugin,
    GovTransitionFilter,
    IngressGovDecision,
    IngressIntentView,
)
from mas.runtime.contracts.governance_judge import Verdict
from mas.runtime.contracts.hooks import hook as plugin_hook
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import EmitHitlRequest
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.ingress import HitlResolve

_DENY = {
    GovDecision.BLOCK,
    GovDecision.SKIP,
    GovDecision.TERMINATE,
    GovDecision.BLACKLIST,
}


_HOLD = {GovDecision.HITL, GovDecision.RETRY, GovDecision.MODIFY}


# What a chain with no plugin answers: it allows.
_EMPTY_CHAIN = Verdict(GovDecision.ALLOW, "governance-chain", "all governance plugins passed this call")


_RESOLVE_HOOK_FAILED: EgressDecision = (
    GovDecision.BLOCK,
    "hitl-resolve-hook-error",
    "the governance check of the approval failed, so the call is refused",
)


def _verify_with(plugin: object, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None:
    verify = plugin_hook(plugin, "governance", "evaluate_hitl_resolve")
    if verify is None:
        return None
    try:
        verdict = verify(request, resolve)
    except Exception:
        return _RESOLVE_HOOK_FAILED
    if verdict is None:
        return None
    try:
        decision, name, reason = verdict
        return (GovDecision(decision), str(name), str(reason)) if decision in _DENY else None
    except (TypeError, ValueError):
        return _RESOLVE_HOOK_FAILED


class GovernancePluginChain:
    """``spec.governance`` is an iptables-style chain, not a sequence.

    The Control set is unordered. Plugins that attach to the same transition
    run in ``priority`` order (higher first, default 0; same priority is the
    plugin id). Callers pass that order in. Observability plugins are a
    *sequence*: every listed plugin sees every event. Governance plugins are
    a *chain*: each plugin either passes and the next rule runs, or it errors
    and the chain stops with that verdict.
    Remaining plugins are not consulted.

    * ALLOW / LOG — pass. Continue to the next plugin.
    * BLOCK / SKIP / TERMINATE / BLACKLIST — error. Exit the chain and
      return that verdict.
    * HITL / RETRY / MODIFY — hold. Not a pass and not an error; keep
      walking so a later plugin can still BLOCK. If the chain ends without
      an error, the first hold is the verdict.

    A plugin that does not apply to this call MUST pass (ALLOW) so later
    rules can run.

    ``on_transition`` fans out to each child (optional hook). This plugin
    itself declares no ``transition_filters``, so the driver delivers the
    full stream and each child applies its own filters.
    """

    def __init__(self, plugins: list[GovernancePlugin]) -> None:
        self._plugins = list(plugins)

    @property
    def plugins(self) -> tuple[GovernancePlugin, ...]:
        return tuple(self._plugins)

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> EgressDecision:
        hold: Verdict | None = None
        log: Verdict | None = None
        allow: Verdict | None = None
        for plugin in self._plugins:
            answer = plugin.evaluate_egress(intent, config=config)
            decision, name, reason = answer
            client_text = getattr(answer, "client_text", False)
            if decision == GovDecision.HITL and intent.hitl_approved:
                decision, name, reason = GovDecision.ALLOW, "hitl-override", "a prior human approval covers this call"
                client_text = False
            verdict = Verdict(decision, name, reason, client_text=client_text)
            if decision in _DENY:
                return verdict
            if decision in _HOLD and hold is None:
                hold = verdict
            elif decision == GovDecision.LOG:
                log = verdict
            else:
                allow = verdict
        return hold or log or allow or _EMPTY_CHAIN

    def evaluate_hitl_resolve(self, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None:
        """First deny wins, in chain order, as for egress. An exception or a malformed verdict is a BLOCK."""
        for plugin in self._plugins:
            verdict = _verify_with(plugin, request, resolve)
            if verdict is not None:
                return verdict
        return None

    def on_transition(self, transition: object) -> None:
        for plugin in self._plugins:
            on_transition = plugin_hook(plugin, "governance", "on_transition")
            if on_transition is None:
                continue
            filters_fn = plugin_hook(plugin, "governance", "transition_filters")
            if filters_fn:
                specs = list(filters_fn() or [])
                if specs:
                    matches = getattr(specs[0], "matches", None)
                    if callable(matches) and not any(
                        getattr(spec, "matches", lambda _t: False)(transition) for spec in specs
                    ):
                        continue
            on_transition(transition)


def evaluate_egress_at_chokepoint(
    intent: EgressIntentView,
    *,
    config: KernelConfig,
    plugin: GovernancePlugin | None = None,
    hitl_gov_override: bool = False,
) -> EgressDecision:
    """Return the ``(decision, policy_name, reason)`` egress verdict for one call.

    The chain always runs. A prior human approval (``hitl_gov_override``) only
    turns a HITL hold into ALLOW for this call; a deny from any plugin still
    wins, and so does a hold of another kind (RETRY, MODIFY).
    """
    impl = plugin if plugin is not None else config.egress_governance_plugin
    if hitl_gov_override:
        intent = replace(intent, hitl_approved=True)
    verdict = _EMPTY_CHAIN if impl is None else impl.evaluate_egress(intent, config=config)
    if hitl_gov_override and verdict[0] == GovDecision.HITL:
        verdict = GovDecision.ALLOW, "hitl-override", "a prior human approval covers this call"
    # MODIFY runs the call with patched arguments: it is admitted. HITL and RETRY hold it: judged again.
    if verdict[0] not in _DENY and verdict[0] not in {GovDecision.HITL, GovDecision.RETRY}:
        count_if_admitted(intent, config, plugin=impl)
    return verdict


def _admission_policies(config: KernelConfig, impl: object | None) -> list[AdmissionPolicy]:
    """Ceilings that apply: the agent's own (``spec.budget``) and the governance plugins that hold one.

    With governance off only the agent's own apply: the governance plugins are off.
    """
    members: list[object] = list(config.admission_plugins)
    if config.enable_governance and impl is not None:
        members.extend(impl.plugins if isinstance(impl, GovernancePluginChain) else [impl])
    return [member for member in members if plugin_hook(member, "governance", "admission_refusal") is not None]


def admission_refusal(
    config: KernelConfig,
    op: str,
    cid: int | None,
    *,
    internal: bool = False,
    plugin: object | None = None,
) -> str | None:
    """The reason a call is over a ceiling, or ``None``. Only the ceilings are asked, not the chain."""
    impl = plugin if plugin is not None else config.egress_governance_plugin
    for policy in _admission_policies(config, impl):
        text = policy.admission_refusal(op, cid, config=config, internal=internal)
        if text is not None:
            return text
    return None


def count_if_admitted(intent: EgressIntentView, config: KernelConfig, *, plugin: object | None = None) -> None:
    """Count an egress the chain let through, unless a ceiling refuses it (the engine then answers the refusal)."""
    from mas.runtime.state.accounting import record_call

    if admission_refusal(config, intent.op, intent.correlation_id, plugin=plugin) is None:
        record_call(config, intent.op, cid=intent.correlation_id)


def admit_internal_llm(config: KernelConfig) -> str | None:
    """Admit an LLM call the engine makes itself: ceilings only, then count it. Returns the refusal, or ``None``.

    These calls (the history summarizer, a retry after a truncated answer) are never judged again, so
    they are always counted, and the governance chain is not run on them.
    """
    from mas.runtime.state.accounting import record_call

    refusal = admission_refusal(config, "LLM_CALL", None, internal=True)
    if refusal is None:
        record_call(config, "LLM_CALL")
    return refusal


def verify_hitl_resolve(plugin: object | None, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None:
    """Ask the governance plugin (or chain) to check a HITL answer. ``None`` means the ALLOW stands."""
    if plugin is None:
        return None
    return _verify_with(plugin, request, resolve)


class ChainableIngressPlugin(Protocol):
    plugin_id: str

    def evaluate_ingress(self, intent: IngressIntentView, *, config: KernelConfig) -> IngressGovDecision: ...


@dataclass(frozen=True)
class RegisteredIngressPlugin:
    plugin: ChainableIngressPlugin
    filter: GovTransitionFilter = field(default_factory=GovTransitionFilter)
    chain: Literal["stop", "continue"] = "stop"
    priority: int = 0


INGRESS_HITL = "ingress_hitl"


def ingress_hitl_rule(plugin: Any, cfg: Mapping[str, Any], *, priority: int = 0) -> RegisteredIngressPlugin | None:
    """The rule that puts ``plugin`` on the ingress chain for tool results, or ``None``.

    A plugin takes part only when its class declares the ``ingress_hitl`` capability (``CAPABILITIES``: it can hold a
    tool result for a human) and its config in the spec sets ``hitl_on_tool_result``. A plugin that does not declare
    it never judges a result, whatever its config says.
    """
    if INGRESS_HITL not in getattr(plugin, "CAPABILITIES", ()) or not cfg.get("hitl_on_tool_result"):
        return None
    return RegisteredIngressPlugin(
        plugin=plugin,
        filter=GovTransitionFilter(hook="ingress", response_kind=("TOOL_RESULT",)),
        chain="stop",
        priority=priority,
    )


def evaluate_ingress_chain(
    intent: IngressIntentView,
    *,
    config: KernelConfig,
    plugins: list[RegisteredIngressPlugin] | None = None,
    skip_hitl: bool = False,
) -> IngressGovDecision:
    """First matching plugin wins unless it returns chain=continue; no plugin taking the return allows it.

    ``skip_hitl``: a result hold was already answered this turn, so a plugin's HITL is not
    a match. Later plugins still run, and a deny from one of them still wins.
    """
    chain = plugins if plugins is not None else list(getattr(config, "ingress_governance_plugins", ()))
    for entry in chain:
        if not entry.filter.matches_ingress(intent):
            continue
        decision = entry.plugin.evaluate_ingress(intent, config=config)
        if decision.chain == "continue" or entry.chain == "continue":
            continue
        if skip_hitl and decision.action == GovernanceAction.HITL:
            continue
        _log_ingress(intent, decision)
        return decision
    decision = IngressGovDecision(
        action=GovernanceAction.ALLOW, message="no ingress governance plugin judged this response"
    )
    _log_ingress(intent, decision)
    return decision


def _log_ingress(intent: IngressIntentView, decision: IngressGovDecision) -> None:
    from mas.runtime.reliability.log import log_ingress

    log_ingress(
        action=decision.action.value if hasattr(decision.action, "value") else str(decision.action),
        failure_class=intent.failure_class,
        failure_code=intent.failure_code,
        retry_count=intent.retry_count,
        max_retries=intent.max_retries,
        message=decision.message,
    )
