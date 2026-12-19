#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Policy and workflow tables as a governance plugin: the vetoes of ``dp_scheduler.call`` and ``dp_scheduler.resolved``.

The kernel asks its governance chain before every call leaves. This plugin puts a :class:`PolicySet` in that chain: it
turns the call into value-free *facts* (``op``, ``tool``, ``args``), offers them to the tables on
``dp_scheduler.call`` and maps the strictest answer to the verdict the chain already understands (``allow`` -> ALLOW,
``hold`` -> HITL, ``block`` -> BLOCK, ``end`` -> TERMINATE). A human's allow of a held call is offered to the tables
on ``dp_scheduler.resolved``, so a table that asked for it (a manager's approval) moves on. Strictest wins in the
chain too, so a table can only make an agent stricter than the rest of its governance, never looser.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.machines.policy import PolicySet

if TYPE_CHECKING:
    from mas.runtime.boundary.gov.policy import EgressIntentView
    from mas.runtime.kernel.config import KernelConfig

_VERDICT = {
    "": GovDecision.ALLOW,
    "allow": GovDecision.ALLOW,
    "hold": GovDecision.HITL,
    "block": GovDecision.BLOCK,
    "end": GovDecision.TERMINATE,
}
_ANSWER_OF_RESOLUTION = {"ALLOW": "allow", "SCHEDULE": "allow"}


class PolicyGovernance:
    """The governance plugin of a :class:`PolicySet` (``plugin_id`` ``policy-tables``)."""

    plugin_id = "policy-tables"

    def __init__(self, policies: PolicySet) -> None:
        self.policies = policies

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> tuple[Any, str, str]:  # noqa: ARG002
        facts = {"op": intent.op, "tool": intent.tool_name, "args": dict(intent.tool_arguments or {})}
        answer = self.policies.offer("dp_scheduler.call", facts)
        verdict = _VERDICT[answer]
        if verdict == GovDecision.ALLOW:
            return verdict, self.plugin_id, "no policy table objects to this call"
        return verdict, self.plugin_id, f"a policy table answers {answer} to this call"

    def evaluate_hitl_resolve(self, request: Any, resolve: Any) -> tuple[Any, str, str] | None:  # noqa: ARG002
        """Offer the human's answer to the tables (``dp_scheduler.resolved``). It never refuses the answer itself."""
        choice = getattr(resolve.resolution, "value", str(resolve.resolution))
        self.policies.offer("dp_scheduler.resolved", {"answer": _ANSWER_OF_RESOLUTION.get(choice, choice.lower())})
        return None


def with_policies(config: KernelConfig, policies: PolicySet) -> KernelConfig:
    """``config`` whose governance chain also runs the policy tables (the default profile still runs when the
    config names no plugin)."""
    from dataclasses import replace

    from mas.runtime.boundary.gov.plugin import GovernancePluginChain, egress_from_config

    class _Profile:
        plugin_id = "governance-profile"

        def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> tuple[Any, str, str]:
            return egress_from_config(intent, config=config)

    inner = config.egress_governance_plugin
    rest = list(inner.plugins) if isinstance(inner, GovernancePluginChain) else [inner or _Profile()]
    chain = GovernancePluginChain([PolicyGovernance(policies), *rest])
    return replace(config, egress_governance_plugin=chain, policies=policies)
