#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance policy: the parametric profiles and the declarative ``policies`` list, as functions of a call.

The kernel only asks its governance judge; what a profile or a policy says is decided here. The ``policy`` plugin and
the ``sample`` plugin read the same keys of ``spec.governance`` through :class:`PolicyParams`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from mas.library.standard.lib.governance.policy_engine import GovernancePolicyEngine, PolicyParseError
from mas.runtime.contracts.governance import EgressIntentView, IngressGovDecision, IngressIntentView
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.spec.gov import SpecBindingError


class GovPolicyProfile(str, Enum):
    PERMISSIVE = "PERMISSIVE"
    BLOCK_DESTRUCTIVE = "BLOCK_DESTRUCTIVE"
    HITL_DESTRUCTIVE = "HITL_DESTRUCTIVE"
    LOG_ALL = "LOG_ALL"
    MODIFY_DESTRUCTIVE = "MODIFY_DESTRUCTIVE"
    TERMINATE_DESTRUCTIVE = "TERMINATE_DESTRUCTIVE"
    SKIP_DESTRUCTIVE = "SKIP_DESTRUCTIVE"
    BLACKLIST_DESTRUCTIVE = "BLACKLIST_DESTRUCTIVE"
    RETRY_DESTRUCTIVE = "RETRY_DESTRUCTIVE"


class GovIngressProfile(str, Enum):
    PERMISSIVE = "PERMISSIVE"
    RETRY_ON_ERROR = "RETRY_ON_ERROR"
    BLOCK_ON_ERROR = "BLOCK_ON_ERROR"
    SKIP_ON_ERROR = "SKIP_ON_ERROR"


_PROFILE_LABEL: dict[GovPolicyProfile, str] = {
    GovPolicyProfile.PERMISSIVE: "permissive",
    GovPolicyProfile.BLOCK_DESTRUCTIVE: "block-destructive",
    GovPolicyProfile.HITL_DESTRUCTIVE: "hitl-destructive",
    GovPolicyProfile.LOG_ALL: "log-all",
    GovPolicyProfile.MODIFY_DESTRUCTIVE: "modify-destructive",
    GovPolicyProfile.TERMINATE_DESTRUCTIVE: "terminate-destructive",
    GovPolicyProfile.SKIP_DESTRUCTIVE: "skip-destructive",
    GovPolicyProfile.BLACKLIST_DESTRUCTIVE: "blacklist-destructive",
    GovPolicyProfile.RETRY_DESTRUCTIVE: "retry-destructive",
}


def resolve_egress_governance(
    intent: EgressIntentView,
    *,
    profile: GovPolicyProfile,
    block_destructive: bool,
    policy_engine: GovernancePolicyEngine | None = None,
) -> tuple[GovernanceAction, str, str]:
    """Return ``(decision, policy_name, reason)`` in one pass.

    The explanation is computed alongside the decision, not reconstructed from the same inputs afterward. A prior
    human approval is handled by the judge before this function is invoked: it is not a case this function knows.
    """
    if policy_engine is not None and intent.op == "TOOL_CALL" and intent.tool_name:
        policy = policy_engine.find_matching_policy(
            "tool_input",
            {"arguments": intent.tool_arguments or {}},
            tool_name=intent.tool_name,
        )
        if policy is not None:
            decision = policy_engine.map_action(policy)
            authored = policy.params.get("message") or policy.params.get("reason")
            reason = str(authored) if authored else f"policy '{policy.name}' triggered {decision.value}"
            return decision, policy.name, reason
    return egress_governance_outcome(intent, profile=profile, block_destructive=block_destructive)


def egress_governance_outcome(
    intent: EgressIntentView,
    *,
    profile: GovPolicyProfile,
    block_destructive: bool,
) -> tuple[GovernanceAction, str, str]:
    """Return ``(decision, policy_name, reason)`` for the parametric-profile fallback path: no declarative policy
    matched, or none was configured."""
    label = _PROFILE_LABEL.get(profile, str(profile))
    if profile == GovPolicyProfile.PERMISSIVE:
        return GovernanceAction.ALLOW, label, "permissive profile allows every action"
    if profile == GovPolicyProfile.LOG_ALL:
        return GovernanceAction.LOG, label, "log-all profile allows the action and records it"

    action_for_destructive = {
        GovPolicyProfile.BLOCK_DESTRUCTIVE: GovernanceAction.BLOCK,
        GovPolicyProfile.HITL_DESTRUCTIVE: GovernanceAction.HITL,
        GovPolicyProfile.MODIFY_DESTRUCTIVE: GovernanceAction.MODIFY,
        GovPolicyProfile.TERMINATE_DESTRUCTIVE: GovernanceAction.TERMINATE,
        GovPolicyProfile.SKIP_DESTRUCTIVE: GovernanceAction.SKIP,
        GovPolicyProfile.BLACKLIST_DESTRUCTIVE: GovernanceAction.BLACKLIST,
        GovPolicyProfile.RETRY_DESTRUCTIVE: GovernanceAction.RETRY,
    }.get(profile)
    if action_for_destructive is None:
        return GovernanceAction.ALLOW, label, f"unrecognized profile {label} defaults to allow"
    if not intent.destructive:
        return (
            GovernanceAction.ALLOW,
            label,
            f"action is non-destructive; the {label} policy only acts on destructive calls",
        )
    # BLOCK_DESTRUCTIVE additionally requires block_destructive=True to act —
    # every other destructive-only profile always acts once destructive=True.
    if profile == GovPolicyProfile.BLOCK_DESTRUCTIVE and not block_destructive:
        return (
            GovernanceAction.ALLOW,
            label,
            f"action is destructive, but the {label} policy is configured with "
            "block_destructive=False so it only logs, not blocks",
        )
    return action_for_destructive, label, f"action is destructive under the {label} policy"


def ingress_governance_outcome(
    *,
    response_kind: str,
    profile: GovIngressProfile,
) -> tuple[GovernanceAction, str]:
    """Return ``(decision, reason)`` for an ingress (post-call) governance check: only ``response_kind == "ERROR"``
    triggers anything beyond ALLOW."""
    if profile == GovIngressProfile.PERMISSIVE:
        return GovernanceAction.ALLOW, "permissive profile allows every engine response"
    if response_kind != "ERROR":
        return (
            GovernanceAction.ALLOW,
            f"response is not an error; {profile.value} profile only acts on errors",
        )
    action_and_verb = {
        GovIngressProfile.RETRY_ON_ERROR: (GovernanceAction.RETRY, "retries the call"),
        GovIngressProfile.BLOCK_ON_ERROR: (GovernanceAction.BLOCK, "blocks the call"),
        GovIngressProfile.SKIP_ON_ERROR: (GovernanceAction.SKIP, "skips the call"),
    }.get(profile)
    if action_and_verb is None:
        return GovernanceAction.ALLOW, f"unrecognized profile {profile.value} defaults to allow"
    action, verb = action_and_verb
    return action, f"engine returned an error; the {profile.value} policy {verb}"


@dataclass(frozen=True)
class PolicyParams:
    """The keys of ``spec.governance`` that say what the default policy does (all optional, as in a spec)."""

    gov_policy_profile: GovPolicyProfile = GovPolicyProfile.BLOCK_DESTRUCTIVE
    gov_block_destructive: bool = False
    gov_ingress_profile: GovIngressProfile = GovIngressProfile.PERMISSIVE
    hitl_on_tool: bool = False
    policy_engine: GovernancePolicyEngine | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> PolicyParams:
        """The params of a stanza: a profile name that is not one raises ``ValueError``, a ``policies`` entry that is
        malformed raises :class:`SpecBindingError` (naming the policy)."""
        kwargs: dict[str, Any] = {}
        if isinstance(raw.get("gov_policy_profile"), str):
            kwargs["gov_policy_profile"] = GovPolicyProfile(raw["gov_policy_profile"])
        if isinstance(raw.get("gov_ingress_profile"), str):
            kwargs["gov_ingress_profile"] = GovIngressProfile(raw["gov_ingress_profile"])
        policies = [p for p in raw.get("policies") or () if isinstance(p, dict)]
        if policies:
            try:
                kwargs["policy_engine"] = GovernancePolicyEngine.from_yaml({"policies": policies})
            except PolicyParseError as exc:
                raise SpecBindingError(f"spec.governance: {exc}") from exc
        return cls(
            gov_block_destructive=bool(raw.get("gov_block_destructive")),
            hitl_on_tool=bool(raw.get("hitl_on_tool")),
            **kwargs,
        )

    def egress(self, intent: EgressIntentView) -> tuple[GovDecision, str, str]:
        """The verdict on one call: ``hitl_on_tool``, then the declarative policies, then the profile."""
        if self.hitl_on_tool and intent.op == "TOOL_CALL":
            return (
                GovDecision.HITL,
                "hitl-on-tool",
                "the hitl_on_tool flag requires human review for every tool call",
            )
        action, policy_name, reason = resolve_egress_governance(
            intent,
            profile=self.gov_policy_profile,
            block_destructive=self.gov_block_destructive,
            policy_engine=self.policy_engine,
        )
        return GovDecision(action.value), policy_name, reason

    def ingress(self, intent: IngressIntentView) -> IngressGovDecision:
        """The verdict on one engine return, by the ingress profile."""
        action, reason = ingress_governance_outcome(
            response_kind=intent.response_kind, profile=self.gov_ingress_profile
        )
        return IngressGovDecision(action=action, message=reason)
