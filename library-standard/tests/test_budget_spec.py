#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Agent ``spec.budget`` (shipped in v0.2.0) is turned into a ceiling that answers the way it always did."""

from __future__ import annotations

import logging

import pytest
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.library.standard.plugins.governance.policy import PolicyPlugin
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.deprecation import reset_deprecation_warnings
from mas.runtime.edge.gov_chain import GovernancePluginChain, evaluate_egress_at_chokepoint
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.spec.gov import SpecBindingError, build_kernel_config, parse_gov_spec


def test_spec_budget_becomes_a_ceiling_outside_the_governance_chain() -> None:
    config = build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_tool_calls": 3, "max_llm_calls": 5}})
    (plugin,) = config.admission_plugins
    assert isinstance(plugin, BudgetPlugin)
    assert (plugin.max_tool_calls, plugin.max_llm_calls, plugin.on_exceeded) == (3, 5, "respond")
    assert isinstance(config.egress_governance_plugin, PolicyPlugin)


def test_an_empty_spec_budget_adds_nothing() -> None:
    config = build_kernel_config(parse_gov_spec(None), agent_spec={"tools": [{"module_path": "x"}], "budget": {}})
    assert config.admission_plugins == ()


def test_the_default_policy_still_runs_beside_spec_budget() -> None:
    """``hitl_on_tool`` holds a tool call with or without a ceiling."""
    from dataclasses import replace

    verdicts = []
    for spec in ({}, {"budget": {"max_llm_calls": 9}}):
        config = build_kernel_config(replace(parse_gov_spec(None), hitl_on_tool=True), agent_spec=spec)
        intent = EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1, tool_name="t")
        verdicts.append(evaluate_egress_at_chokepoint(intent, config=config)[0])
    assert verdicts == [GovDecision.HITL, GovDecision.HITL]


def test_a_budget_plugin_named_in_governance_is_independent_of_spec_budget() -> None:
    config = build_kernel_config(
        parse_gov_spec([{"budget": {"max_llm_calls": 9, "max_tool_calls": 1}}]),
        agent_spec={"budget": {"max_llm_calls": 3, "max_tool_calls": 4}},
    )
    chain = config.egress_governance_plugin
    assert isinstance(chain, BudgetPlugin)
    assert (chain.max_llm_calls, chain.max_tool_calls, chain.on_exceeded) == (9, 1, "terminate")
    (own,) = config.admission_plugins
    assert isinstance(own, BudgetPlugin)
    assert (own.max_llm_calls, own.max_tool_calls) == (3, 4)
    assert not isinstance(chain, GovernancePluginChain)


def test_spec_budget_without_the_plugin_installed_fails_at_load(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.registry import get_registry

    real = get_registry()

    class _WithoutBudget:
        def resolve_by_type(self, plugin_type: str, name: str):
            return None if name == "budget" else real.resolve_by_type(plugin_type, name)

        def __getattr__(self, name: str):
            return getattr(real, name)

    monkeypatch.setattr("mas.runtime.registry.get_registry", lambda: _WithoutBudget())
    with pytest.raises(SpecBindingError, match="budget@v1 governance plugin"):
        build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_llm_calls": 1}})


@pytest.mark.parametrize(
    ("given", "applied"),
    [(True, 1), (3.0, 3), (2.5, 3), (-4, 0), (-0.5, 0), (float("nan"), 0)],
)
def test_odd_ceilings_are_coerced_with_one_warning(given, applied, caplog: pytest.LogCaptureFixture) -> None:
    reset_deprecation_warnings()
    with caplog.at_level(logging.WARNING, logger="mas.runtime"):
        config = build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_llm_calls": given}})
        build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_llm_calls": given}})
    (plugin,) = config.admission_plugins
    assert plugin.max_llm_calls == applied
    assert (
        sum("max_llm_calls" in record.getMessage() and "applies as" in record.getMessage() for record in caplog.records)
        == 1
    )


def test_an_infinite_ceiling_is_no_ceiling() -> None:
    config = build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_llm_calls": float("inf")}})
    assert config.admission_plugins == ()


@pytest.mark.parametrize("meaningless", ["3", [3], {"n": 3}])
def test_a_ceiling_that_is_not_a_number_fails_at_load(meaningless) -> None:
    with pytest.raises(SpecBindingError, match="spec.budget.max_tool_calls must be a number"):
        build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_tool_calls": meaningless}})
