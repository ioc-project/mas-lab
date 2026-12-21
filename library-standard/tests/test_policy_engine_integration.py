#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Declarative governance policy engine integration."""

from mas.library.standard.lib.governance.policy_engine import (
    ConditionEvaluator,
    GovernancePolicyEngine,
    PolicyDefinition,
    PolicyTrigger,
)
from mas.runtime.schema.governance import GovernanceAction


def test_condition_evaluator_numeric_compare():
    assert ConditionEvaluator.evaluate("budget.used > 5", {"budget": {"used": 10}})


def test_policy_engine_hitl_on_tool_input():
    engine = GovernancePolicyEngine(
        policies=[
            PolicyDefinition(
                name="confirm-delete",
                trigger=PolicyTrigger(on="tool_input", tool="delete_file", condition="args.force == True"),
                action="hitl",
            )
        ]
    )
    policy = engine.find_matching_policy("tool_input", {"args": {"force": True}}, tool_name="delete_file")
    assert policy is not None
    assert engine.map_action(policy) == GovernanceAction.HITL
    assert engine.find_matching_policy("tool_input", {"args": {"force": False}}, tool_name="delete_file") is None
