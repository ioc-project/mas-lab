#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The budget governance plugin reads native accounting and stops the run at the cap."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.runtime.boundary.gov.plugin import evaluate_egress_at_chokepoint
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec
from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting


def _intent(op: str, cid: int) -> EgressIntentView:
    return EgressIntentView(op=op, destructive=False, correlation_id=cid)


def _decide(plugin: BudgetPlugin, op: str, cid: int, *, config: KernelConfig | None = None) -> GovDecision:
    return evaluate_egress_at_chokepoint(
        _intent(op, cid),
        config=config or KernelConfig(),
        plugin=plugin,
    )[0]


def test_llm_calls_stop_at_the_cap() -> None:
    plugin = BudgetPlugin(max_llm_calls=2)
    config = KernelConfig()
    assert [_decide(plugin, "LLM_CALL", cid, config=config) for cid in (1, 2, 3)] == [
        GovDecision.ALLOW,
        GovDecision.ALLOW,
        GovDecision.TERMINATE,
    ]


def test_tool_calls_have_their_own_cap() -> None:
    plugin = BudgetPlugin(max_llm_calls=1, max_tool_calls=1)
    config = KernelConfig()
    assert _decide(plugin, "TOOL_CALL", 1, config=config) is GovDecision.ALLOW
    assert _decide(plugin, "TOOL_CALL", 2, config=config) is GovDecision.TERMINATE
    assert _decide(plugin, "LLM_CALL", 3, config=config) is GovDecision.ALLOW


def test_a_call_already_counted_passes_again() -> None:
    plugin = BudgetPlugin(max_tool_calls=1)
    config = KernelConfig()
    assert _decide(plugin, "TOOL_CALL", 7, config=config) is GovDecision.ALLOW
    assert _decide(plugin, "TOOL_CALL", 7, config=config) is GovDecision.ALLOW
    accounting = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(accounting, Accounting)
    assert accounting.count("TOOL_CALL") == 1


def test_unset_means_no_limit_and_other_operations_pass() -> None:
    plugin = BudgetPlugin()
    config = KernelConfig()
    assert all(_decide(plugin, "LLM_CALL", cid, config=config) is GovDecision.ALLOW for cid in range(50))
    assert _decide(BudgetPlugin(max_llm_calls=0), "MEMORY_WRITE", 1) is GovDecision.ALLOW


@pytest.mark.parametrize("bad", [-1, True, 1.5, "3"])
def test_a_ceiling_must_be_a_non_negative_integer(bad: object) -> None:
    with pytest.raises(ValueError, match="must be an integer >= 0"):
        BudgetPlugin(max_llm_calls=bad)  # type: ignore[arg-type]


def test_it_is_built_by_name_from_a_governance_list() -> None:
    config = build_kernel_config(parse_gov_spec([{"budget": {"max_llm_calls": 3}}]))
    plugin = config.egress_governance_plugin
    assert isinstance(plugin, BudgetPlugin)
    assert plugin.max_llm_calls == 3


def test_the_reason_at_the_ceiling_says_how_many_were_used() -> None:
    plugin = BudgetPlugin(max_llm_calls=1)
    config = KernelConfig()
    assert _decide(plugin, "LLM_CALL", 1, config=config) is GovDecision.ALLOW
    decision, name, reason = evaluate_egress_at_chokepoint(_intent("LLM_CALL", 2), config=config, plugin=plugin)
    assert (decision, name, reason) == (GovDecision.TERMINATE, "budget", "budget exceeded: 1 of 1 LLM calls used")


def test_a_ceiling_that_responds_lets_the_call_through_and_gives_the_refusal_to_the_engine() -> None:
    plugin = BudgetPlugin(max_tool_calls=1, on_exceeded="respond")
    config = KernelConfig(egress_governance_plugin=plugin)
    assert _decide(plugin, "TOOL_CALL", 1, config=config) is GovDecision.ALLOW
    assert _decide(plugin, "TOOL_CALL", 2, config=config) is GovDecision.ALLOW
    accounting = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(accounting, Accounting)
    assert accounting.count("TOOL_CALL") == 1
    assert plugin.admission_refusal("TOOL_CALL", 2, config=config) == "Budget exceeded: max tool calls reached."
    assert plugin.admission_refusal("TOOL_CALL", 1, config=config) is None
    assert plugin.admission_refusal("LLM_CALL", 3, config=config, internal=True) is None


def test_on_exceeded_is_one_of_two_values() -> None:
    with pytest.raises(ValueError, match="on_exceeded"):
        BudgetPlugin(on_exceeded="explode")
