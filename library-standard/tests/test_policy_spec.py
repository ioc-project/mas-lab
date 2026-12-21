#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The default governance policy is installed by the binder: the spec keys that configure it, and where it stands."""

from __future__ import annotations

import dataclasses

import pytest
from mas.library.standard.lib.governance.policy_engine import GovernancePolicyEngine, PolicyParseError
from mas.library.standard.plugins.governance.policy import PolicyPlugin
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.edge.gov_chain import GovernancePluginChain, evaluate_egress_at_chokepoint
from mas.runtime.spec.gov import SpecBindingError, build_kernel_config, parse_gov_spec


def _policy(name: str, action: str = "log") -> dict:
    return {
        "name": name,
        "trigger": {"on": "tool_input", "tool": "*", "condition": "", "evaluation": "deterministic"},
        "action": action,
    }


def _call(**kw) -> EgressIntentView:
    return EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1, tool_name="lookup", **kw)


def test_a_spec_that_lists_no_plugin_runs_the_default_policy() -> None:
    config = build_kernel_config(parse_gov_spec(None))
    assert isinstance(config.egress_governance_plugin, PolicyPlugin)
    decision, name, reason = evaluate_egress_at_chokepoint(_call(), config=config)
    assert (decision.value, name) == ("ALLOW", "block-destructive")
    assert reason == "action is non-destructive; the block-destructive policy only acts on destructive calls"


def test_the_keys_of_the_binding_configure_the_default_policy() -> None:
    binding = dataclasses.replace(
        parse_gov_spec([]),
        gov_policy_profile="HITL_DESTRUCTIVE",
        hitl_on_tool=True,
        gov_ingress_profile="BLOCK_ON_ERROR",
    )
    config = build_kernel_config(binding)
    assert evaluate_egress_at_chokepoint(_call(), config=config)[:2] == ("HITL", "hitl-on-tool")
    assert config.hitl_on_tool is True


def test_a_listed_plugin_replaces_the_default_policy_on_egress_only() -> None:
    """With a plugin listed the profile is not asked on egress (as before); on ingress it still is."""
    config = build_kernel_config(parse_gov_spec([{"budget": {"gov_ingress_profile": "BLOCK_ON_ERROR"}}]))
    assert not isinstance(config.egress_governance_plugin, PolicyPlugin)
    last = config.ingress_governance_plugins[-1].plugin
    assert isinstance(last, PolicyPlugin)
    assert last.params.gov_ingress_profile.value == "BLOCK_ON_ERROR"


def test_the_default_policy_is_the_last_rule_of_the_ingress_chain() -> None:
    config = build_kernel_config(parse_gov_spec([{"sample_governance": {"hitl_on_tool_result": True}}]))
    plugins = [entry.plugin for entry in config.ingress_governance_plugins]
    assert len(plugins) == 2 and isinstance(plugins[-1], PolicyPlugin)


def test_the_policy_can_be_listed_like_any_plugin() -> None:
    config = build_kernel_config(parse_gov_spec([{"policy": {"gov_policy_profile": "LOG_ALL"}}, "budget"]))
    chain = config.egress_governance_plugin
    assert isinstance(chain, GovernancePluginChain)
    assert any(isinstance(p, PolicyPlugin) for p in chain.plugins)


def test_build_kernel_config_wires_merged_policies() -> None:
    binding = parse_gov_spec(
        [
            {"sample_governance": {"policies": [_policy("p1")]}},
            {"sample_governance": {"policies": [_policy("p2")]}},
        ]
    )
    config = build_kernel_config(binding)
    engine = config.ingress_governance_plugins[-1].plugin.params.policy_engine
    assert isinstance(engine, GovernancePolicyEngine)
    assert {p.name for p in engine.policies} == {"p2"}


def test_malformed_policy_raises_spec_binding_error_regression() -> None:
    """A malformed declarative policy (unrecognized action) raises this module's own SpecBindingError, as every other
    malformed governance shape does, and names the policy."""
    binding = parse_gov_spec(
        [
            {
                "sample_governance": {
                    "policies": [{"name": "bad-policy", "trigger": {"on": "tool_input"}, "action": "not_a_real_action"}]
                }
            }
        ]
    )
    with pytest.raises(SpecBindingError, match="bad-policy"):
        build_kernel_config(binding)


def test_malformed_policy_missing_trigger_key_raises_spec_binding_error() -> None:
    binding = parse_gov_spec([{"sample_governance": {"policies": [{"name": "no-trigger", "action": "block"}]}}])
    with pytest.raises(SpecBindingError, match="no-trigger"):
        build_kernel_config(binding)


@pytest.mark.parametrize(
    "trigger", ["tool_output", "llm_output", "delegation_output", "budget_threshold", "event", "tool_failure_streak"]
)
def test_a_trigger_point_nothing_evaluates_is_refused(trigger: str) -> None:
    with pytest.raises(PolicyParseError, match="invalid trigger point"):
        GovernancePolicyEngine.from_yaml({"policies": [{"name": "p", "trigger": {"on": trigger}, "action": "block"}]})
