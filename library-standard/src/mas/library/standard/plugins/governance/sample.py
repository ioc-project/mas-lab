#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Sample governance plugin — reference HITL on tool egress and tool-result ingress."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from mas.library.standard.lib.governance.policy import PolicyParams, resolve_egress_governance
from mas.runtime.contracts.governance import EgressDecision, EgressIntentView, IngressGovDecision, IngressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction


@dataclass(frozen=True)
class SampleGovernanceConfig:
    hitl_on_tool: bool = False
    hitl_on_tool_result: bool = False
    hitl_once_per_turn: bool = False
    gov_trigger_destructive: bool = False


class SampleGovernancePlugin:
    """Manifest-driven governance — maps plugin config to egress/ingress decisions."""

    plugin_id = "sample_governance@v1"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset({"ingress_hitl"})  # it can hold a tool result for a human

    def __init__(self, **raw: object) -> None:
        self._cfg = SampleGovernanceConfig(
            hitl_on_tool=bool(raw.get("hitl_on_tool", False)),
            hitl_on_tool_result=bool(raw.get("hitl_on_tool_result", False)),
            hitl_once_per_turn=bool(raw.get("hitl_once_per_turn", False)),
            gov_trigger_destructive=bool(raw.get("gov_trigger_destructive", False)),
        )
        self._policy = PolicyParams.from_mapping(raw)

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> EgressDecision:
        if self._cfg.hitl_on_tool and intent.op == "TOOL_CALL":
            return (
                GovDecision.HITL,
                "sample_governance-hitl-on-tool",
                "the sample_governance plugin's hitl_on_tool option requires human review for every tool call",
            )
        action, policy_name, reason = resolve_egress_governance(
            intent,
            profile=self._policy.gov_policy_profile,
            block_destructive=self._policy.gov_block_destructive,
            policy_engine=self._policy.policy_engine,
        )
        return GovDecision(action.value), policy_name, reason

    def evaluate_ingress(self, intent: IngressIntentView, *, config: KernelConfig) -> IngressGovDecision:
        if self._cfg.hitl_on_tool_result and intent.response_kind == "TOOL_RESULT":
            return IngressGovDecision(
                action=GovernanceAction.HITL,
                message=(
                    "the sample_governance plugin's hitl_on_tool_result option "
                    "requires human review of every tool result"
                ),
            )
        return self._policy.ingress(intent)
