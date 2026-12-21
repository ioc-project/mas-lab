#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The declarative governance policy: profiles, ``hitl_on_tool`` and the ``policies`` list, as a governance plugin.

A spec that lists no governance plugin gets this one, built from the flat keys of ``spec.governance``; it is also at
the end of the ingress chain, where it judges an engine return no other plugin took. The kernel only asks its
governance judge: what a profile or a policy says is decided here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.lib.governance.policy import GovIngressProfile, GovPolicyProfile, PolicyParams
from mas.runtime.contracts.governance import EgressIntentView, IngressGovDecision, IngressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision

_POLICY: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "enabled": {"type": "boolean"},
        "trigger": {
            "type": "object",
            "properties": {
                "on": {"type": "string"},
                "tool": {"type": "string"},
                "condition": {"type": "string"},
                "evaluation": {"type": "string"},
                "threshold": {},
                "reset_on": {},
            },
        },
        "action": {"type": "string"},
        "params": {"type": "object"},
        "recovery": {"type": "object"},
    },
}


class PolicyPlugin:
    """What ``gov_policy_profile``, ``gov_block_destructive``, ``gov_ingress_profile``, ``hitl_on_tool`` and
    ``policies`` say, as a verdict on each call and each engine return."""

    plugin_id = "policy"
    capabilities: ClassVar[frozenset[str]] = frozenset({"egress", "ingress", "declarative"})
    # The one trigger point a ``policies`` entry runs at; the others the parser accepts are never evaluated.
    triggers: ClassVar[tuple[str, ...]] = ("tool_input",)
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "properties": {
            "gov_policy_profile": {"enum": [p.value for p in GovPolicyProfile]},
            "gov_block_destructive": {"type": "boolean"},
            "gov_ingress_profile": {"enum": [p.value for p in GovIngressProfile]},
            "hitl_on_tool": {"type": "boolean"},
            "policies": {"type": "array", "items": _POLICY},
        },
    }

    def __init__(self, **raw: object) -> None:
        self.params = PolicyParams.from_mapping(raw)

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        return self.params.egress(intent)

    def evaluate_ingress(self, intent: IngressIntentView, *, config: KernelConfig) -> IngressGovDecision:  # noqa: ARG002
        return self.params.ingress(intent)
