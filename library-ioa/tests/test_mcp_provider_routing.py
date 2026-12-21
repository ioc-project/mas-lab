# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A tool server of kind ``mcp`` in the infra is given to the MCP provider the plugin registers."""

from __future__ import annotations

from mas.runtime.registry.tool_provider_registry import providers_from_manifest


def test_mcp_provider_is_created_from_infra_without_agent_provider_fields():
    providers = providers_from_manifest(
        {"spec": {}},
        tool_servers=[
            {
                "id": "mcp-tools",
                "protocol": "mcp",
                "transport": "streamable-http",
                "url": "http://127.0.0.1:9001/mcp",
            }
        ],
    )
    assert len(providers) == 1
    assert providers[0].kind == "mcp"
    assert providers[0].provider_name == "mcp-tools"
    assert providers[0].tools_claim == "*"


def test_local_dependency_claim_explicitly_reselects_local_beside_mcp():
    providers = providers_from_manifest(
        {"spec": {}},
        tool_servers=[
            {"id": "mcp-tools", "protocol": "mcp", "url": "http://127.0.0.1:9001/mcp"},
            {"id": "local", "protocol": "local", "tools": "*"},
        ],
    )
    assert [provider.kind for provider in providers] == ["mcp", "local"]
    assert providers[1].implicit is False


def test_local_dependency_without_claim_preserves_spec_tools_beside_mcp():
    providers = providers_from_manifest(
        {"spec": {"tools": [{"name": "calc"}]}},
        tool_servers=[
            {"id": "local", "protocol": "local", "tools_dir": "tools"},
            {"id": "mcp-tools", "protocol": "mcp", "url": "http://127.0.0.1:9001/mcp"},
        ],
    )

    assert [provider.kind for provider in providers] == ["mcp", "local"]
    assert providers[1].tools_claim == "*"
