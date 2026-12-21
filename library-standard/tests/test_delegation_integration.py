#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Delegation manifest → OpenAI tool schema integration."""

from mas.library.standard.lib.comm.delegation_policy import delegation_targets, uses_llm_peer_delegation
from mas.runtime.contracts.delegation import parse_delegate_tool_name


def test_delegation_targets_from_the_agents_own_peers():
    manifest = {
        "metadata": {"name": "moderator"},
        "spec": {"communication": {"peers": ["planner", "reviewer"]}},
    }
    assert delegation_targets(manifest, agent_id="moderator") == ["planner", "reviewer"]


def test_delegation_without_collaboration_block():
    manifest = {
        "metadata": {"name": "entry"},
        "spec": {"communication": {"peers": ["alpha", "beta", "gamma"]}},
    }
    assert delegation_targets(manifest, agent_id="entry") == ["alpha", "beta", "gamma"]


def test_topology_only_workflow_allows_delegate_tools_when_style_is_typed():
    manifest = {
        "metadata": {"name": "schedule_agent"},
        "spec": {
            "communication": {"peers": ["itinerary_agent"]},
        },
    }
    assert uses_llm_peer_delegation(manifest)
    assert delegation_targets(manifest, agent_id="schedule_agent") == ["itinerary_agent"]


def test_topology_without_delegates_uses_capability_contract():
    manifest = {
        "metadata": {"name": "generalist"},
        "spec": {"communication": {"peers": []}},
    }
    assert uses_llm_peer_delegation(manifest)
    assert delegation_targets(manifest) == []


def test_delegation_targets_unknown_agent_id_returns_empty():
    manifest = {
        "spec": {
            "workflow": {
                "nodes": [
                    {"id": "entry", "delegates_to": ["alpha"]},
                    {"id": "other", "delegates_to": ["beta"]},
                ],
            },
        },
    }
    assert delegation_targets(manifest, agent_id="missing") == []


def test_parse_delegate_tool_name():
    assert parse_delegate_tool_name("delegate_to_telemetry") == "telemetry"
    assert parse_delegate_tool_name("delegate_to_") is None
    assert parse_delegate_tool_name("delegate_to_ ") is None
    assert parse_delegate_tool_name("calculator") is None
