#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Flavour ``bind``: agents linked to endpoint rows, the session wiring, every entry point, ``--flavour PATH``."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import slim_node_fake as slim_fake
import yaml
from mas.ctl.compose.models import AgentBindSlice, EffectiveBindManifest, PlacementPlan, ResolvedInfra
from mas.ctl.compose.runner import ComposeResult
from mas.ctl.executor.mas_session import MaterializedMas, wire_peer_delegation
from mas.ctl.executor.stacks import ChainHandles
from mas.ctl.infra.bind import BindError, apply_agent_call_stacks, bind_flavour
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.session.flavour import FlavourError, resolve_flavour
from mas.ctl.validate import validate_file
from mas.ctl.workspace.config import WorkspaceConfig
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.secrets import SecretRef, prepare_manifest

FakeWorld = slim_fake.FakeWorld
_SECRET = "e4aaecb9ae0b23b82086bb8a8633e01fba16ae8d9c1379a613c00838"
_BOTH = ["connect", "listen"]
_NODE = {
    "protocol": "slim",
    "url": "http://127.0.0.1:46357",
    "identity": "acme/lab/desk",
    "secret": {"secret": "slim"},
    "usage": _BOTH,
}
_NODE_A2A = {**_NODE, "identity": "acme/lab/desk-a2a"}
_ROWS = {
    "desk-node": _NODE,
    "desk-node-a2a": _NODE_A2A,
    "desk-a2a": {"protocol": "a2a-rpc", "usage": _BOTH},
    "desk-group": {"protocol": "local-group", "identity": "acme/lab/desk", "usage": _BOTH},
    "outage-server": {"protocol": "a2a", "url": "http://127.0.0.1:9003", "usage": _BOTH},
    "agent-hub": {"protocol": "http", "url": "https://hub.example.test/agents/{agent}"},
}
_DESK = ["triage", "billing", "outage"]


def _write(path: Path, doc: dict) -> Path:
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return path


def _rows(**extra: dict) -> dict:
    """Application rows as the infra loader hands them on: checked, ``{secret: ...}`` hydrated."""
    return prepare_manifest({**{name: dict(row) for name, row in _ROWS.items()}, **extra})


def _bind(bind: dict, *, agents: list[str] | None = None, rows: dict | None = None) -> ResolvedInfra:
    return bind_flavour(
        ResolvedInfra(applications=rows if rows is not None else _rows()), {"bind": bind}, agent_ids=agents or _DESK
    )


# --- bind_flavour -----------------------------------------------------------------------------------------------


def test_the_default_chain_links_every_agent_and_infra_keeps_no_endpoint_row() -> None:
    resolved = _bind({"agent_comm": ["desk-node", "desk-a2a"]})
    chain = resolved.agent_chains["triage"]
    assert [layer["row"] for layer in chain] == ["desk-node", "desk-a2a"]
    assert chain[0]["params"] == {
        "url": "http://127.0.0.1:46357",
        "identity": "acme/lab/desk",
        "secret": SecretRef(name="slim"),
    }
    assert chain[0]["usage"] == _BOTH
    assert set(resolved.agent_chains) == set(_DESK)
    assert all(usage == ["connect"] for usage in resolved.agent_usage.values())
    assert "desk-node" not in resolved.applications and "desk-a2a" not in resolved.applications


def test_a_chain_missing_a_declared_need_is_refused_at_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    compose = importlib.import_module("mas.runtime.layers.compose")
    rows = {"a2a-rpc": {"requires_below": ["identity"]}}
    real = compose._layer_entry_attributes
    monkeypatch.setattr(compose, "_layer_entry_attributes", lambda name: rows.get(name) or real(name))
    with pytest.raises(
        BindError, match=r"chain of agent 'triage': layer 'a2a-rpc' needs a layer that provides 'identity'"
    ):
        _bind({"agent_comm": ["desk-node", "desk-a2a"]})


def test_an_agent_entry_sets_its_own_chain_and_its_usage() -> None:
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "agents": {"billing": {"agent_comm": ["desk-node-a2a", "desk-a2a"]}, "outage": {"usage": "connect"}},
        }
    )
    assert [layer["row"] for layer in resolved.agent_chains["billing"]] == ["desk-node-a2a", "desk-a2a"]
    assert [layer["row"] for layer in resolved.agent_chains["outage"]] == ["desk-node"]
    assert resolved.agent_usage == {
        "triage": ["connect"],
        "billing": ["connect"],
        "outage": ["connect"],
    }


def test_an_agent_input_chain_is_kept_apart_from_its_agent_comm_chain() -> None:
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "agents": {"triage": {"input": ["desk-node-a2a", "desk-a2a"]}},
        }
    )
    assert [layer["row"] for layer in resolved.agent_input_chains["triage"]] == ["desk-node-a2a", "desk-a2a"]
    assert [layer["row"] for layer in resolved.agent_chains["triage"]] == ["desk-node"]
    assert set(resolved.agent_input_chains) == {"triage"}
    assert "desk-node-a2a" not in resolved.applications


def test_an_input_chain_alone_puts_the_agent_on_no_agent_comm_chain() -> None:
    resolved = _bind({"agents": {"triage": {"input": ["desk-node-a2a", "desk-a2a"]}}})
    assert "triage" in resolved.agent_input_chains and not resolved.agent_chains


def test_an_input_chain_may_not_share_its_bottom_with_the_agent_comm_chain() -> None:
    with pytest.raises(BindError, match="bottom"):
        _bind({"agent_comm": ["desk-node"], "agents": {"triage": {"input": ["desk-node", "desk-a2a"]}}})


def test_bind_usage_hosts_every_agent_that_omits_its_own() -> None:
    resolved = _bind({"agent_comm": ["desk-node"], "usage": ["connect", "listen"]})
    assert all(usage == _BOTH for usage in resolved.agent_usage.values())
    resolved = _bind(
        {"agent_comm": ["desk-node"], "usage": ["connect", "listen"], "agents": {"outage": {"usage": "connect"}}}
    )
    assert resolved.agent_usage == {"triage": _BOTH, "billing": _BOTH, "outage": ["connect"]}


def test_stack_kind_is_a_named_list_of_layers(tmp_path: Path) -> None:
    path = tmp_path / "desk-llm.yaml"
    path.write_text(
        "apiVersion: infra/v1\n"
        "kind: Stack\n"
        "metadata: {name: desk-llm}\n"
        "spec:\n"
        "  layers:\n"
        "    - {layer: retry, for: [llm]}\n"
        "    - {layer: openai, for: [llm]}\n",
        encoding="utf-8",
    )
    resolved = resolve_infra_refs([str(path)], anchor=tmp_path, catalog=True)
    assert [step.get("layer") for step in resolved.stacks["desk-llm"]] == ["retry", "openai"]


def test_stack_kind_validates(tmp_path: Path) -> None:
    path = tmp_path / "desk-llm.yaml"
    path.write_text(
        "apiVersion: infra/v1\n"
        "kind: Stack\n"
        "metadata: {name: desk-llm}\n"
        "spec:\n"
        "  layers:\n"
        "    - {layer: retry, for: [llm]}\n"
        "    - {layer: openai, for: [llm]}\n",
        encoding="utf-8",
    )
    result = validate_file(path, kind="infra", strict=True)
    assert result.ok, result.issues


def test_the_documented_stack_example_resolves_validates_and_binds(tmp_path: Path) -> None:
    stack = tmp_path / "hardened-llm.yaml"
    stack.write_text(
        "apiVersion: infra/v1\nkind: Stack\nmetadata: {name: hardened-llm}\nspec:\n  layers:\n"
        "    - layer: retry\n      for: [llm]\n      params: {max_attempts: 3}\n"
        "    - layer: circuit_breaker\n      for: [llm]\n",
        encoding="utf-8",
    )
    assert validate_file(stack, kind="infra", strict=True).ok
    flavour = {"bind": {"llm": {"stack": "hardened-llm"}, "agents": {"planner": {"llm": {"stack": "hardened-llm"}}}}}
    base = resolve_infra_refs([str(stack)], anchor=tmp_path, catalog=True)
    bound = bind_flavour(base, flavour, agent_ids=["planner"])
    assert [step["layer"] for step in bound.agent_llm_pipelines["planner"]] == ["retry", "circuit_breaker"]


def test_bind_llm_does_not_invent_an_llm_endpoint() -> None:
    steps = [{"layer": "retry", "for": ["llm"]}]
    bound = bind_flavour(ResolvedInfra(stacks={"s": steps}), {"bind": {"llm": {"stack": "s"}}}, agent_ids=["a"])
    assert not bound.llm_proxy
    assert bound.llm_stack == steps


def test_flavour_bind_llm_validates(tmp_path: Path) -> None:
    path = tmp_path / "desk.yaml"
    path.write_text(
        "apiVersion: flavour/v1\nkind: Flavour\nmetadata: {name: desk}\nspec:\n  bind:\n    llm: {stack: desk-llm}\n",
        encoding="utf-8",
    )
    result = validate_file(path, kind="flavour", strict=True)
    assert result.ok, result.issues


def test_bind_llm_stack_prepends_layers_to_the_llm_pipeline() -> None:
    steps = [{"layer": "retry", "for": ["llm"]}, {"layer": "openai", "for": ["llm"]}]
    resolved = bind_flavour(
        ResolvedInfra(
            applications=_rows(),
            stacks={"desk-llm": steps},
            llm_proxy={"pipeline": [{"layer": "llm_cache"}]},
            llm_proxies={"arm": {"pipeline": [{"layer": "llm_cache"}]}},
        ),
        {"bind": {"llm": {"stack": "desk-llm"}}},
        agent_ids=_DESK,
    )
    assert [step["layer"] for step in resolved.llm_proxy["pipeline"]] == ["retry", "openai", "llm_cache"]
    assert [step["layer"] for step in resolved.llm_proxies["arm"]["pipeline"]] == ["retry", "openai", "llm_cache"]


def test_bind_tools_stack_prepends_layers_to_the_tool_pipeline() -> None:
    steps = [{"layer": "retry", "for": ["tool"]}]
    resolved = bind_flavour(
        ResolvedInfra(
            applications=_rows(),
            stacks={"desk-tools": steps},
            tool_pipeline=[{"layer": "llm_cache"}],
            tool_server_registry={"mcp-web": {"protocol": "mcp", "pipeline": []}},
        ),
        {"bind": {"tools": {"stack": "desk-tools"}}},
        agent_ids=_DESK,
    )
    assert [step["layer"] for step in resolved.tool_pipeline] == ["retry", "llm_cache"]
    assert [step["layer"] for step in resolved.tool_server_registry["mcp-web"]["pipeline"]] == ["retry"]


def test_bind_llm_omitted_attaches_no_stack() -> None:
    resolved = bind_flavour(
        ResolvedInfra(applications=_rows(), stacks={"desk-llm": [{"layer": "retry"}]}, llm_proxy={"pipeline": []}),
        {"bind": {"agent_comm": ["desk-node"]}},
        agent_ids=_DESK,
    )
    assert resolved.llm_stack == []
    assert resolved.llm_proxy["pipeline"] == []
    assert resolved.agent_llm_pipelines == {}


def test_bind_llm_unknown_stack_is_refused() -> None:
    with pytest.raises(BindError, match="no Stack row"):
        bind_flavour(
            ResolvedInfra(applications=_rows()),
            {"bind": {"llm": {"stack": "missing"}}},
            agent_ids=_DESK,
        )


def test_bind_agents_llm_replaces_the_session_stack_for_that_agent() -> None:
    default = [{"layer": "retry", "for": ["llm"]}]
    own = [{"layer": "llm_cache", "for": ["llm"]}]
    resolved = bind_flavour(
        ResolvedInfra(
            applications=_rows(),
            stacks={"desk-llm": default, "outage-llm": own},
            llm_proxy={"pipeline": [{"layer": "delay"}]},
        ),
        {
            "bind": {
                "llm": {"stack": "desk-llm"},
                "agents": {"outage": {"llm": {"stack": "outage-llm"}}},
            }
        },
        agent_ids=_DESK,
    )
    assert [step["layer"] for step in resolved.llm_proxy["pipeline"]] == ["retry", "delay"]
    assert [step["layer"] for step in resolved.agent_llm_pipelines["triage"]] == ["retry"]
    assert [step["layer"] for step in resolved.agent_llm_pipelines["outage"]] == ["llm_cache"]
    outage = apply_agent_call_stacks(resolved, "outage")
    triage = apply_agent_call_stacks(resolved, "triage")
    assert [step["layer"] for step in outage.llm_proxy["pipeline"]] == ["llm_cache", "delay"]
    assert [step["layer"] for step in triage.llm_proxy["pipeline"]] == ["retry", "delay"]


def test_bind_agents_tools_replaces_the_session_stack_for_that_agent() -> None:
    default = [{"layer": "retry", "for": ["tool"]}]
    own = [{"layer": "delay", "for": ["tool"]}]
    resolved = bind_flavour(
        ResolvedInfra(
            applications=_rows(),
            stacks={"desk-tools": default, "outage-tools": own},
            tool_pipeline=[{"layer": "llm_cache"}],
            tool_server_registry={"mcp-web": {"protocol": "mcp", "pipeline": []}},
        ),
        {
            "bind": {
                "tools": {"stack": "desk-tools"},
                "agents": {"outage": {"tools": {"stack": "outage-tools"}}},
            }
        },
        agent_ids=_DESK,
    )
    outage = apply_agent_call_stacks(resolved, "outage")
    assert [step["layer"] for step in outage.tool_pipeline] == ["delay", "llm_cache"]
    assert [step["layer"] for step in outage.tool_server_registry["mcp-web"]["pipeline"]] == ["delay"]


def test_agents_from_manifest_lists_the_agent_llm_stack() -> None:
    from mas.ctl.infra.show import agents_from_manifest

    default = [{"layer": "retry", "for": ["llm"]}]
    own = [{"layer": "llm_cache", "for": ["llm"]}]
    resolved = bind_flavour(
        ResolvedInfra(applications=_rows(), stacks={"desk-llm": default, "outage-llm": own}),
        {
            "bind": {
                "llm": {"stack": "desk-llm"},
                "agents": {"outage": {"llm": {"stack": "outage-llm"}}},
            }
        },
        agent_ids=_DESK,
    )
    rows = {
        row["id"]: row
        for row in agents_from_manifest(
            {
                "kind": "MAS",
                "spec": {"agency": {"agents": [{"id": "outage"}, {"id": "triage"}]}},
            },
            infra=resolved,
        )
    }
    assert rows["outage"]["llm"] == ["llm_cache"]
    assert rows["triage"]["llm"] == ["retry"]


def test_flavour_bind_agent_llm_validates(tmp_path: Path) -> None:
    path = tmp_path / "desk.yaml"
    path.write_text(
        "apiVersion: flavour/v1\n"
        "kind: Flavour\n"
        "metadata: {name: desk}\n"
        "spec:\n"
        "  bind:\n"
        "    llm: {stack: desk-llm}\n"
        "    agents:\n"
        "      outage:\n"
        "        llm: {stack: outage-llm}\n",
        encoding="utf-8",
    )
    result = validate_file(path, kind="flavour", strict=True)
    assert result.ok, result.issues


def test_no_bind_leaves_released_agent_rows_as_they_are_and_links_no_agent() -> None:
    rows = {"outage": {"protocol": "a2a", "url": "http://127.0.0.1:9003", "usage": "connect"}}
    resolved = bind_flavour(ResolvedInfra(applications=rows), None, agent_ids=_DESK)
    assert resolved.agent_chains == {}
    assert resolved.applications == rows


def test_a_released_agent_row_keeps_its_direct_path_beside_a_default_chain() -> None:
    released = {"protocol": "a2a", "url": "http://127.0.0.1:9003", "usage": "connect"}
    resolved = _bind({"agent_comm": ["desk-node"]}, rows=_rows(outage=released))
    assert "outage" not in resolved.agent_chains
    assert resolved.applications["outage"] == released


def test_a_one_row_chain_on_an_a2a_server_is_the_released_direct_path() -> None:
    resolved = _bind(
        {"agent_comm": ["desk-node"], "agents": {"outage": {"agent_comm": ["outage-server"], "usage": "connect"}}}
    )
    assert "outage" not in resolved.agent_chains
    assert resolved.applications["outage"] == {
        "protocol": "a2a",
        "url": "http://127.0.0.1:9003",
        "usage": ["connect"],
    }
    with pytest.raises(BindError, match="usage listen is not a capability of row 'outage-server'"):
        _bind(
            {"agents": {"outage": {"agent_comm": ["outage-server"], "usage": "listen"}}},
            rows=_rows(**{"outage-server": {"protocol": "a2a", "url": "http://127.0.0.1:9003"}}),
        )
    assert "outage-server" not in resolved.applications


@pytest.mark.parametrize(
    ("bind", "rows", "message"),
    [
        ({"agent_comm": ["nowhere"]}, None, "names 'nowhere', which is no Application row"),
        (
            {"agent_comm": ["desk-node"], "usage": "listen"},
            _rows(**{"desk-node": {**_NODE, "usage": "connect"}}),
            "bind.agents.triage: usage listen is not a capability of row 'desk-node'",
        ),
        (
            {"agent_comm": ["desk-node"], "usage": "listen"},
            _rows(**{"desk-node": {k: v for k, v in _NODE.items() if k != "usage"}}),
            "usage listen is not a capability of row 'desk-node' \\(its usage is \\['connect'\\]\\)",
        ),
        (
            {"agent_comm": ["desk-node"], "agents": {"billing": {"params": {"desk-a2a": {"x": 1}}}}},
            None,
            "bind.agents.billing.params names 'desk-a2a', which is not a row of the agent's chain",
        ),
        (
            {
                "agent_comm": ["desk-node"],
                "agents": {"billing": {"params": {"desk-node": {"identity": "{team}", "secret": {"secret": "slim"}}}}},
            },
            None,
            "identity holds \\{team\\}; the only placeholder is \\{agent\\}",
        ),
        (
            {"agent_comm": ["desk-node"], "agents": {"billing": {"params": {"desk-node": {"id": 1, "secret": "x"}}}}},
            None,
            "a secret field must be a SecretRef",
        ),
        ({"agents": {"billing": {"params": {"desk-node": {"x": 1}}}}}, None, "has usage or params but no chain"),
        ({"agent_comm": ["bogus"]}, _rows(bogus={"protocol": "nope"}), "unknown layer 'nope'"),
        ({"agent_comm": ["desk-a2a"]}, None, "the first layer must be a transport; 'a2a-rpc' needs a layer below"),
        ({"agent_comm": ["outage-server"]}, None, "'outage-server' is a link to one agent's own url"),
        ({"agent_comm": ["desk-a2a", "desk-node"]}, None, "the first layer must be a transport; 'a2a-rpc' needs"),
        ({"agent_comm": ["desk-node", "outage-server"]}, None, "layer 1 \\('a2a'\\) is a transport; only the first"),
        ({"agent_comm": ["outage-server", "desk-node"]}, None, "layer 1 \\('slim'\\) is a transport; only the first"),
        ({"agents": {"ghost": {"usage": "connect"}}}, None, "bind.agents names 'ghost', which is no agent"),
        ({"agents": {"billing": {"usage": "connect"}}}, None, "has usage or params but no chain"),
        ({"agent_comm": ["triage"]}, _rows(triage=dict(_NODE)), "names a row that is also an agent"),
        (
            {"agent_comm": ["desk-node"]},
            _rows(billing={"protocol": "a2a", "usage": "connect"}),
            "'billing': an agent-keyed row needs url",
        ),
        (
            {"agent_comm": ["desk-node"], "agents": {"billing": {"agent_comm": ["desk-node", "desk-a2a"]}}},
            None,
            "its bottom row 'desk-node' is also the bottom of another chain",
        ),
        (
            {"agents": {"outage": {"agent_comm": ["outage-server"]}}},
            _rows(**{"outage-server": {"protocol": "a2a", "usage": _BOTH}}),
            "'outage-server': bind.agents.outage.agent_comm reaches the agent at this row, so it needs url",
        ),
        (
            {"agent_comm": ["desk-node"], "agents": {"outage": {"usage": "connect"}}},
            _rows(outage={"protocol": "a2a", "url": "http://127.0.0.1:9", "usage": "connect"}),
            "is an agent-keyed row, so bind.agents.outage cannot also link it",
        ),
    ],
)
def test_a_bad_bind_is_refused(bind: dict, rows: dict | None, message: str) -> None:
    with pytest.raises(BindError, match=message):
        _bind(bind, rows=rows)


def test_an_agent_keyed_row_of_an_addressless_exposure_needs_no_url() -> None:
    """``agentbridge-stdio`` serves on the process's own pipes: its row has no url; another protocol's row does."""
    rows = _rows(billing={"protocol": "agentbridge-stdio", "usage": "listen"})
    _bind({"agent_comm": ["desk-node"]}, rows=rows)
    with pytest.raises(BindError, match="'billing': an agent-keyed row needs url"):
        _bind({"agent_comm": ["desk-node"]}, rows=_rows(billing={"protocol": "a2a", "usage": "listen"}))


@pytest.mark.parametrize(
    "bind",
    [
        ["desk-node"],
        {"agent_comm": "desk-node"},
        {"agent_comm": []},
        {"agent_comm": ["desk-node", "desk-node"]},
        {"agents": {"billing": ["desk-node"]}},
        {"agents": {"billing": {"agent_comm": []}}},
        {"agents": {"billing": {"usage": "serve"}}},
        {"agents": {"billing": {"params": {"desk-node": 1}}}},
        {"agent_comm": ["desk-node"], "wires": []},
        {"llm": ["desk-llm"]},
        {"tools": ["mcp-tools"]},
    ],
)
def test_the_flavour_schema_refuses_a_bad_bind(bind: object) -> None:
    from mas.ctl.validate import validate_data

    flavour = {"apiVersion": "flavour/v1", "kind": "Flavour", "metadata": {"name": "f"}, "spec": {"bind": bind}}
    assert not validate_data(flavour, kind="flavour", strict=True, resolve_refs=False).ok


def test_a_connect_only_transport_cannot_declare_listen_and_connect_is_fine() -> None:
    rows = _rows(web={"protocol": "http", "url": "https://agents.example.test", "usage": _BOTH})
    with pytest.raises(BindError, match="Application 'web': usage listen: the http transport only connects"):
        _bind({"agent_comm": ["web"]}, rows=rows)
    rows = _rows(web={"protocol": "http", "url": "https://agents.example.test"})
    resolved = _bind({"agent_comm": ["web"]}, rows=rows)
    assert all(usage == ["connect"] for usage in resolved.agent_usage.values())
    with pytest.raises(BindError, match="usage listen is not a capability of row 'web'"):
        _bind({"agent_comm": ["web"], "usage": "listen"}, rows=rows)
    resolved = _bind({"agent_comm": ["web"], "agents": {a: {"usage": "connect"} for a in _DESK}}, rows=rows)
    assert resolved.agent_chains["triage"][0]["type"] == "http"


@pytest.mark.parametrize("agent_id", ["a/b", "a?b", "a#b", "a b", "a%2Fb", "é", ".", ".."])
def test_an_agent_id_outside_the_safe_set_cannot_fill_a_template(agent_id: str) -> None:
    flavour = {"agent_comm": ["desk-node"], "agents": {agent_id: {"agent_comm": ["agent-hub"], "usage": "connect"}}}
    with pytest.raises(BindError, match=r"cannot fill \{agent\} in url; an id there holds only letters"):
        _bind(flavour, agents=["triage", agent_id])
    safe = {"agent_comm": ["desk-node"], "agents": {"b.c_d-1": {"agent_comm": ["agent-hub"], "usage": "connect"}}}
    assert _bind(safe, agents=["b.c_d-1"]).agent_chains["b.c_d-1"][0]["params"]["url"].endswith("/agents/b.c_d-1")


@pytest.mark.parametrize(
    ("agent_id", "message"),
    [
        ("a.b", r"agent 'a.b' cannot ride row 'desk-node' \(layer 'slim'\): SLIM agent id cannot contain '\.': 'a\.b'"),
        ("a b", r"agent 'a b' cannot ride row 'desk-node' \(layer 'slim'\): illegal name part 'a b'"),
        ("x/y", r"agent 'x/y' cannot ride row 'desk-node' \(layer 'slim'\): agent id 'x/y' is outside the identity"),
    ],
)
def test_an_agent_id_the_layer_cannot_name_is_refused_at_bind_time(agent_id: str, message: str) -> None:
    """The SLIM grammar is stricter than the ``{agent}`` url grammar; the row does not use ``{agent}``."""
    with pytest.raises(BindError, match=message):
        _bind({"agent_comm": ["desk-node"]}, agents=["triage", agent_id])
    with pytest.raises(BindError, match=message):  # a per-agent chain is checked too
        _bind({"agents": {agent_id: {"agent_comm": ["desk-node", "desk-a2a"]}}}, agents=["triage", agent_id])


def test_the_layers_above_the_bottom_and_the_identity_are_checked_too() -> None:
    rows = _rows(**{"desk-node": {**_NODE, "identity": "acme/lab/de.sk"}})
    with pytest.raises(BindError, match=r"agent 'triage' cannot ride row 'desk-node' .*service cannot contain '\.'"):
        _bind({"agent_comm": ["desk-node"]}, rows=rows)
    rows = _rows(**{"desk-node": {**_NODE, "identity": "acme/desk"}})
    with pytest.raises(BindError, match=r"agent 'triage' cannot ride row 'desk-node' .*three-part"):
        _bind({"agent_comm": ["desk-node"]}, rows=rows)


def test_an_id_with_a_dot_rides_layers_whose_grammar_allows_it() -> None:
    for chain in (["desk-group"], ["agent-hub"]):
        resolved = _bind({"agent_comm": chain, "agents": {"a.b": {"usage": "connect"}}}, agents=["a.b"])
        assert set(resolved.agent_chains) == {"a.b"}


def test_a_template_row_serves_each_agent_at_its_own_url_and_params_override_it() -> None:
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "agents": {
                "billing": {"agent_comm": ["agent-hub", "desk-a2a"], "usage": "connect"},
                "outage": {
                    "agent_comm": ["agent-hub", "desk-a2a"],
                    "usage": "connect",
                    "params": {"agent-hub": {"url": "https://outage.example.test/a2a"}},
                },
            },
        }
    )
    assert resolved.agent_chains["billing"][0]["params"]["url"] == "https://hub.example.test/agents/billing"
    assert resolved.agent_chains["outage"][0]["params"]["url"] == "https://outage.example.test/a2a"
    assert resolved.agent_chains["billing"][0]["chain"] == "agent-hub+desk-a2a@billing"
    assert resolved.agent_chains["triage"][0]["chain"] == "desk-node"  # no template, one chain for all
    templated = _bind(
        {
            "agent_comm": ["desk-node"],
            "agents": {
                "billing": {"params": {"desk-node": {"identity": "acme/{agent}/desk", "secret": {"secret": "slim"}}}}
            },
        }
    )
    assert templated.agent_chains["billing"][0]["params"]["identity"] == "acme/billing/desk"


_BEARER = {"Authorization": {"secret": {"name": "a2a", "prefix": "Bearer "}}}
_PEER = {"url": "http://127.0.0.1:9003", "headers": _BEARER}
_MOVED = {"url": "http://127.0.0.1:9999"}


def _lay_over_peer(tmp_path: Path, via: str, change: dict) -> dict:
    """*change* laid over the ``peer`` row by a Flavour bind override, a later infra row or a CLI override."""
    if via == "flavour":
        rows = _rows(peer={**_PEER, "protocol": "a2a", "usage": "connect"})
        bind = {"agents": {"outage": {"agent_comm": ["peer"], "params": {"peer": change}}}}
        return _bind(bind, rows=rows).applications["outage"]
    doc = {"apiVersion": "infra/v1", "kind": "ToolServerRegistry", "metadata": {"name": "t"}}
    first = _write(tmp_path / "a.yaml", {**doc, "spec": {"tool_servers": [{"id": "peer", "protocol": "mcp", **_PEER}]}})
    if via == "merge":
        second = _write(tmp_path / "b.yaml", {**doc, "spec": {"tool_servers": [{"id": "peer", **change}]}})
        return resolve_infra_refs([str(first), str(second)], anchor=tmp_path).tool_server_registry["peer"]
    overrides = tuple(f"infra:spec.tool_servers[id=peer].{key}={json.dumps(value)}" for key, value in change.items())
    return resolve_infra_refs([str(first)], anchor=tmp_path, overrides=overrides).tool_server_registry["peer"]


@pytest.mark.parametrize("via", ["flavour", "merge", "cli"])
@pytest.mark.parametrize(
    "change,refused",
    [
        (_MOVED, True),
        ({"verify_ssl": False}, True),
        ({**_MOVED, "headers": {"Authorization": {"secret": "other"}}}, False),
        ({"timeout": 5}, False),
    ],
)
def test_moving_a_row_with_secret_credentials_must_restate_them(
    tmp_path: Path, via: str, change: dict, refused: bool
) -> None:
    # kills: an override sending a row's SecretRef credentials to an endpoint the row did not name
    if refused:
        with pytest.raises((ValueError, RuntimeError), match=r"changes \w+ of a row that holds SecretRef credentials"):
            _lay_over_peer(tmp_path, via, change)
        return
    assert _lay_over_peer(tmp_path, via, change)["url"] == change.get("url", _PEER["url"])


def test_endpoint_rows_validate_against_the_infra_schema_and_a_row_still_needs_protocol(tmp_path: Path) -> None:
    doc = {
        "apiVersion": "infra/v1",
        "kind": "Application",
        "metadata": {"name": "desk"},
        "spec": {"endpoints": {name: dict(row) for name, row in _ROWS.items()}},
    }
    assert validate_file(_write(tmp_path / "desk.yaml", doc), kind="infra", strict=True).ok
    doc["spec"]["endpoints"]["desk-node"]["secret"] = "x" * 40
    assert not validate_file(_write(tmp_path / "secret.yaml", doc), kind="infra", strict=True).ok
    agent_only = {**doc, "spec": {"endpoints": {"billing": {"usage": ["connect", "listen"]}}}}
    assert not validate_file(_write(tmp_path / "agent.yaml", agent_only), kind="infra", strict=True).ok


# --- --flavour PATH ---------------------------------------------------------------------------------------------


def _flavour(tmp_path: Path, spec: dict, *, kind: str = "Flavour") -> Path:
    return _write(
        tmp_path / "desk.yaml", {"apiVersion": "flavour/v1", "kind": kind, "metadata": {"name": "desk"}, "spec": spec}
    )


def test_a_flavour_file_is_read_validated_and_patched(tmp_path: Path) -> None:
    path = _flavour(tmp_path, {"bind": {"agent_comm": ["desk-node"], "agents": {"billing": {"usage": "connect"}}}})
    assert resolve_flavour(str(path))["bind"]["agents"] == {"billing": {"usage": "connect"}}
    patched = resolve_flavour(str(path), overrides=['.flavour.spec.bind.agent_comm=["other"]'])
    assert patched["bind"]["agent_comm"] == ["other"]
    assert resolve_flavour("local") == {}  # a bundled name still works


def test_secret_ref_on_an_application_row_is_kept() -> None:
    rows = _rows(**{"desk-node": {**_NODE, "secret": SecretRef(name="slim")}})
    bound = bind_flavour(
        ResolvedInfra(applications=rows), {"bind": {"agent_comm": ["desk-node"]}}, agent_ids=["triage"]
    )
    assert bound.agent_chains["triage"][0]["params"]["secret"] == SecretRef(name="slim")


def test_a_bad_flavour_file_is_a_flavour_error(tmp_path: Path) -> None:
    with pytest.raises(FlavourError, match="not a kind: Flavour document"):
        resolve_flavour(str(_flavour(tmp_path, {}, kind="Agent")))
    with pytest.raises(FlavourError, match="manifest is invalid"):
        resolve_flavour(str(_flavour(tmp_path, {"bind": {"agent_comm": "desk-node"}})))
    with pytest.raises(FlavourError, match="manifest is invalid"):
        resolve_flavour(str(_flavour(tmp_path, {"bind": {"agents": {"billing": {"usage": "serve"}}}})))
    with pytest.raises(FlavourError, match="cannot be read"):
        resolve_flavour(str(tmp_path / "missing.yaml"))
    with pytest.raises(
        FlavourError, match=r"bundled names: local, prod, prod-hardened\); pass --flavour PATH to a Flavour file"
    ) as exc:
        resolve_flavour("nope")
    assert "flavour list" not in str(exc.value)


# --- session wiring ---------------------------------------------------------------------------------------------

_TRIAGE_TO_BILLING = {"id": "triage", "delegates_to": ["billing"]}


def _materialized(agent_ids: list[str], tmp_path: Path, resolved: ResolvedInfra, nodes: list[dict] | None = None):
    instances = {
        aid: SimpleNamespace(driver=SimpleNamespace(agent_id=None, engine=MagicMock(inner=None))) for aid in agent_ids
    }
    compose = ComposeResult(
        mas_id="desk",
        mas_config={
            "spec": {
                "workflow": {"entry": "triage", "nodes": nodes or [_TRIAGE_TO_BILLING, {"id": "billing"}]},
                "agency": {"agents": [{"id": aid} for aid in agent_ids]},
            }
        },
        effective_bind={},
        placement_plan={},
        deployment={},
        infra_refs=[],
        bind=EffectiveBindManifest(
            mas_id="desk",
            spec_revision="",
            runtime_id="mas-runtime-py",
            deployment_name="local",
            agents=[AgentBindSlice(agent_id=aid, pattern_plugin_id="react@v1") for aid in agent_ids],
        ),
        plan=PlacementPlan(),
        resolved_infra=resolved,
    )
    return SimpleNamespace(
        compose=compose,
        materialized=SimpleNamespace(instances=instances),
        mas_base_dir=tmp_path,
        stack_handles=ChainHandles(),
    )


def _wire(materialized, *, already_wired: set[str] | None = None) -> list[dict]:
    wired: list[dict] = []

    def run_turn(agent_id: str, task: str, *_args: object) -> str:
        return f"ok:{agent_id}:{task}"

    def record(engine, *a, **k):
        del engine, a
        wired.append(k)

    with patch("mas.ctl.executor.mas_session.make_workflow_send", return_value=run_turn):
        with patch(
            "mas.ctl.executor.mas_session.load_agent_manifest_from_bind",
            return_value={"metadata": {"name": "x"}, "spec": {}},
        ):
            with patch("mas.ctl.executor.mas_session.wire_entry_engine_delegation", side_effect=record):
                wire_peer_delegation(materialized, entry_id="triage", already_wired=already_wired or set())
    return wired


@pytest.fixture()
def real_node(monkeypatch: pytest.MonkeyPatch):
    """A real SLIM node inside this process on the rows' port (46357); skips when it is taken or the extra is absent."""
    import socket

    sb = pytest.importorskip("slim_bindings")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 46357)) == 0:
            pytest.skip("port 46357 is taken")
    monkeypatch.setenv("SLIM_SECRET", _SECRET)
    if not sb.is_initialized():
        sb.initialize_with_defaults()
    service = sb.create_service("ctl-test-node")
    service.run_server(sb.new_insecure_server_config("127.0.0.1:46357"))
    yield
    service.stop_server("127.0.0.1:46357")


@pytest.fixture()
def fake_node(monkeypatch: pytest.MonkeyPatch):
    from library_ioa.plugins.slim.actor import ConnectionActor

    monkeypatch.setenv("SLIM_SECRET", _SECRET)
    monkeypatch.setattr("library_ioa.plugins.slim.actor.load_slim_bindings", lambda: slim_fake)
    monkeypatch.setattr(ConnectionActor, "SUBSCRIBE_SETTLE_S", 0.0)
    monkeypatch.setattr(ConnectionActor, "ROUTE_SETTLE_S", 0.0)
    FakeWorld.reset()
    yield FakeWorld.default()
    FakeWorld.reset()


async def test_a_slim_chain_carries_the_send_across_the_node(tmp_path: Path, fake_node) -> None:
    rows = _write(
        tmp_path / "desk.yaml",
        {"apiVersion": "infra/v1", "kind": "Application", "metadata": {"name": "desk"}, "spec": {"endpoints": _ROWS}},
    )
    resolved = bind_flavour(
        resolve_infra_refs([str(rows)], anchor=tmp_path, workspace=WorkspaceConfig({})),
        {"bind": {"agent_comm": ["desk-node"], "usage": ["connect", "listen"]}},
        agent_ids=["triage", "billing"],
    )
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    try:
        caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
        assert caller["comm"].plugin_id == "slim"
        assert caller["comm"]._layers[0].link.name == "acme/lab/desk/triage"
        assert caller["peers"] == ["billing"]
        tool = SendTool(comm=caller["comm"], routes=caller["routes"], allowed_peers=["billing"])
        assert (await tool.asend("billing", "refund")) == "ok:billing:refund"
        assert any(b"refund" in frame for frame in fake_node.frames)
        assert _SECRET not in repr(caller["comm"])
        actor = next(iter(materialized.stack_handles.values()))._services[0].actor
    finally:
        materialized.stack_handles.close()
    assert materialized.stack_handles == {}
    assert actor.thread is None or not actor.thread.is_alive()


async def test_a_local_group_chain_routes_in_process(tmp_path: Path) -> None:
    resolved = _bind({"agent_comm": ["desk-group"], "usage": ["connect", "listen"]}, agents=["triage", "billing"])
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    try:
        caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
        assert caller["comm"]._layers[0].link.name == "acme/lab/desk/triage"
        tool = SendTool(comm=caller["comm"], routes=caller["routes"], allowed_peers=["billing"])
        assert (await tool.asend("billing", "refund")) == "ok:billing:refund"
    finally:
        materialized.stack_handles.close()


def test_a_direct_agent_and_a_connect_only_agent_never_join_the_node(tmp_path: Path, fake_node) -> None:
    del fake_node
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "usage": ["connect", "listen"],
            "agents": {"outage": {"agent_comm": ["outage-server"], "usage": "connect"}, "notes": {"usage": "connect"}},
        },
        agents=["triage", "billing", "outage", "notes"],
    )
    triage = {"id": "triage", "delegates_to": ["billing", "outage", "notes"]}
    nodes = [triage, {"id": "billing"}, {"id": "outage"}, {"id": "notes"}]
    materialized = _materialized(["triage", "billing", "outage", "notes"], tmp_path, resolved, nodes)
    try:
        caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
        routes = caller["routes"]
        assert routes["billing"].handler is caller["comm"]  # over the chain, on the caller's own link
        assert routes["notes"].handler is caller["comm"]  # dialled over the chain; served elsewhere
        assert routes["outage"].kind == "a2a" and routes["outage"].handler is not caller["comm"]
        handle = next(iter(materialized.stack_handles.values()))
        assert set(handle._links) == {"triage", "billing"}  # outage and notes are not served here
    finally:
        materialized.stack_handles.close()


def test_with_no_chain_every_agent_keeps_the_in_process_link(tmp_path: Path) -> None:
    resolved = bind_flavour(ResolvedInfra(applications=_rows()), None, agent_ids=["triage", "billing"])
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
    assert caller["routes"]["billing"].kind == "local"
    assert materialized.stack_handles == {}


def test_a_sender_that_is_not_served_still_gets_a_link_to_reach_its_targets(tmp_path: Path, fake_node) -> None:
    del fake_node
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "usage": ["connect", "listen"],
            "agents": {"triage": {"usage": "connect"}},
        },
        agents=["triage", "billing"],
    )
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    try:
        caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
        assert caller["comm"].plugin_id == "slim"
        assert caller["routes"]["billing"].handler is caller["comm"]
        assert caller["routes"]["triage"].kind == "local"  # not served on the chain, so only the in-process route
    finally:
        materialized.stack_handles.close()


def test_routes_are_set_on_an_agent_wired_before(tmp_path: Path, fake_node) -> None:
    del fake_node
    resolved = _bind({"agent_comm": ["desk-node"]}, agents=["triage", "billing"])
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    engine = MagicMock(inner=None)
    materialized.materialized.instances["triage"].driver.engine = engine
    try:
        with patch("mas.ctl.executor.subagent_spawner.wire_subagent_spawning"):
            _wire(materialized, already_wired={"triage", "billing"})
        routes = engine.delegation.set_routes.call_args[0][0]
        assert routes["billing"].kind == "slim"
    finally:
        materialized.stack_handles.close()


def test_a_process_with_no_sender_serves_its_agents_and_dials_no_one(tmp_path: Path, fake_node) -> None:
    del fake_node
    resolved = _bind({"agent_comm": ["desk-node"], "usage": ["connect", "listen"]}, agents=["billing"])
    materialized = _materialized(["billing"], tmp_path, resolved, [{"id": "billing"}])
    try:
        _wire(materialized)
        handle = next(iter(materialized.stack_handles.values()))
        assert set(handle._links) == {"billing"}
    finally:
        materialized.stack_handles.close()


def test_an_unreachable_node_is_a_chain_start_error_and_closes_the_chains(
    tmp_path: Path, fake_node, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mas.ctl.executor.stacks import ChainStartError

    async def unreachable(self, config: object) -> int:
        raise RuntimeError("node unreachable")

    monkeypatch.setattr(slim_fake.FakeService, "connect_async", unreachable)
    resolved = _bind({"agent_comm": ["desk-node"]}, agents=["triage", "billing"])
    materialized = _materialized(["triage", "billing"], tmp_path, resolved)
    with pytest.raises(ChainStartError, match="bind.agent_comm 'desk-node': agent '.*': slim binding error") as err:
        _wire(materialized)
    assert materialized.stack_handles == {}
    assert _SECRET not in str(err.value)


@pytest.mark.no_secrets
def test_a_missing_secret_names_the_row_and_nothing_starts(tmp_path: Path) -> None:
    resolved = _bind({"agent_comm": ["desk-node"], "usage": ["connect", "listen"]}, agents=["triage"])
    materialized = _materialized(["triage"], tmp_path, resolved, [{"id": "triage"}])
    with pytest.raises(RuntimeError, match="secret:slim"):
        _wire(materialized)
    assert materialized.stack_handles == {}


def test_the_session_chains_close_once_and_closing_none_is_a_no_op(tmp_path: Path) -> None:
    handle = MagicMock()
    owner = MaterializedMas(
        compose=_materialized([], tmp_path, ResolvedInfra()).compose,
        materialized=SimpleNamespace(),
        mas_base_dir=tmp_path,
    )
    owner.stack_handles.add("desk-node", handle)  # a frozen MaterializedMas still holds its chains
    owner.stack_handles.close()
    owner.stack_handles.close()
    handle.close.assert_called_once()
    assert owner.stack_handles == {}
    ChainHandles().close()  # a session that never opened a chain


def test_closing_the_session_chains_closes_every_one_when_one_fails(caplog: pytest.LogCaptureFixture) -> None:
    broken, fine = MagicMock(), MagicMock()
    broken.close.side_effect = RuntimeError("node is gone")
    handles = ChainHandles()
    handles.add("a", broken)
    handles.add("b", fine)
    handles.close()  # cleanup never raises over the error that ended the session
    fine.close.assert_called_once()
    assert handles == {}
    assert any("failed to close stack a" in rec.getMessage() for rec in caplog.records)


# --- per-agent chains -------------------------------------------------------------------------------------------

_PER_AGENT = {
    "agent_comm": ["desk-node"],
    "usage": ["connect", "listen"],
    "agents": {"billing": {"agent_comm": ["desk-node-a2a", "desk-a2a"]}},
}


async def test_a_sender_joins_its_targets_chain_and_each_chain_gets_one_handle(tmp_path: Path, real_node) -> None:
    resolved = _bind(_PER_AGENT)
    nodes = [{"id": "triage", "delegates_to": ["billing", "outage"]}, {"id": "billing"}, {"id": "outage"}]
    materialized = _materialized(_DESK, tmp_path, resolved, nodes)
    try:
        caller = next(item for item in _wire(materialized) if item["entry_agent_id"] == "triage")
        handles = materialized.stack_handles
        assert set(handles) == {"desk-node", "desk-node-a2a+desk-a2a"}
        assert set(handles["desk-node"]._links) == {"triage", "outage"}
        assert set(handles["desk-node-a2a+desk-a2a"]._links) == {"triage", "billing"}
        assert caller["comm"] is handles["desk-node"]._links["triage"]
        billing_route = caller["routes"]["billing"].handler
        assert billing_route is handles["desk-node-a2a+desk-a2a"]._links["triage"]
        assert billing_route._layers[0].link.name == "acme/lab/desk-a2a/triage"
        tool = SendTool(comm=caller["comm"], routes=caller["routes"], allowed_peers=["billing", "outage"])
        assert (await tool.asend("billing", "refund")) == "ok:billing:refund"
        assert (await tool.asend("outage", "down?")) == "ok:outage:down?"
    finally:
        materialized.stack_handles.close()


# --- the commands -----------------------------------------------------------------------------------------------


def _desk_files(tmp_path: Path, *, bind: dict | None = None, two: bool = False) -> tuple[Path, Path, Path]:
    for agent, role in (("triage", "front desk"), ("billing", "refunds")):
        (tmp_path / f"{agent}.yaml").write_text(
            f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {agent}}}\nspec:\n  description: {role}\n",
            encoding="utf-8",
        )
    agents = [{"id": "triage", "ref": "triage.yaml"}]
    nodes: list[dict] = [{"id": "triage"}]
    if two:
        agents.append({"id": "billing", "ref": "billing.yaml"})
        nodes = [{"id": "triage", "delegates_to": ["billing"]}, {"id": "billing"}]
    mas = _write(
        tmp_path / "mas.yaml",
        {
            "apiVersion": "mas/v1",
            "kind": "MAS",
            "metadata": {"name": "desk"},
            "spec": {"agency": {"agents": agents}, "workflow": {"entry": "triage", "nodes": nodes}},
        },
    )
    rows = _write(
        tmp_path / "rows.yaml",
        {"apiVersion": "infra/v1", "kind": "Application", "metadata": {"name": "desk"}, "spec": {"endpoints": _ROWS}},
    )
    flavour = _flavour(tmp_path, {"bind": bind or {"agent_comm": ["desk-group"], "usage": ["connect", "listen"]}})
    return mas, rows, flavour


def _simulated():
    from mas.ctl.session.engine_factory import EngineSelection
    from mas.runtime.engine.simulated import SimulatedEngine

    return EngineSelection(
        engine=SimulatedEngine(llm_next_step=lambda _cid: "STOP", stop_text="hello"), mode="injected"
    )


def _real_materialize(result, **kwargs):
    from mas.ctl.executor.mas_session import materialize_mas_compose

    return materialize_mas_compose(result, **kwargs)


def test_run_mas_applies_the_flavour_bind_and_closes_the_chain(tmp_path: Path) -> None:
    from mas.ctl.executor.run_mas import execute_run_mas

    mas, rows, flavour = _desk_files(tmp_path)
    seen: list[ResolvedInfra] = []
    with patch.object(ChainHandles, "close", autospec=True) as close:
        with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
            with patch(
                "mas.ctl.executor.run_mas.materialize_mas_compose",
                side_effect=lambda result, **kw: seen.append(result.resolved_infra) or _real_materialize(result, **kw),
            ):
                rc = execute_run_mas(
                    mas,
                    prompt="hello",
                    validate=False,
                    infra_refs=["standard:openai", str(rows)],
                    flavour_spec=resolve_flavour(str(flavour)),
                )
    assert rc == 0
    assert [layer["type"] for layer in seen[0].agent_chains["triage"]] == ["local-group"]
    close.assert_called()


def test_run_mas_with_a_bad_bind_exits_one(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from mas.ctl.executor.run_mas import execute_run_mas

    mas, rows, flavour = _desk_files(tmp_path, bind={"agent_comm": ["desk-group"], "agents": {"billng": {}}})
    flavour_spec = yaml.safe_load(flavour.read_text(encoding="utf-8"))["spec"]
    flavour_spec["bind"]["agents"] = {"billng": {"usage": "connect"}}
    caplog.set_level("ERROR")
    rc = execute_run_mas(
        mas, prompt="hello", validate=False, infra_refs=["standard:openai", str(rows)], flavour_spec=flavour_spec
    )
    assert rc == 1
    assert any("bind.agents names 'billng', which is no agent" in rec.message for rec in caplog.records)


@pytest.mark.no_secrets
def test_run_mas_with_a_chain_that_cannot_start_exits_one(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from mas.ctl.executor.run_mas import execute_run_mas

    mas, rows, flavour = _desk_files(tmp_path, bind={"agent_comm": ["desk-node"], "usage": ["connect", "listen"]})
    caplog.set_level("ERROR")
    with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
        rc = execute_run_mas(
            mas,
            prompt="hello",
            validate=False,
            infra_refs=["standard:openai", str(rows)],
            flavour_spec=resolve_flavour(str(flavour)),
        )
    assert rc == 1
    assert any("secret:slim" in rec.message for rec in caplog.records)


def test_run_mas_closes_the_chain_when_wiring_the_peers_cannot_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from mas.ctl.executor.run_mas import execute_run_mas
    from mas.ctl.executor.stacks import ChainStartError

    mas, rows, flavour = _desk_files(tmp_path)
    caplog.set_level("ERROR")
    with patch.object(ChainHandles, "close", autospec=True) as close:
        with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
            with patch("mas.ctl.executor.run_mas.wire_peer_delegation", side_effect=ChainStartError("node is down")):
                rc = execute_run_mas(
                    mas,
                    prompt="hello",
                    validate=False,
                    infra_refs=["standard:openai", str(rows)],
                    flavour_spec=resolve_flavour(str(flavour)),
                )
    assert rc == 1
    assert any("node is down" in rec.message for rec in caplog.records)
    close.assert_called_once()


def test_run_mas_closes_the_chain_when_the_setup_after_it_fails(tmp_path: Path) -> None:
    from mas.ctl.executor.run_mas import execute_run_mas

    mas, rows, flavour = _desk_files(tmp_path)
    with patch.object(ChainHandles, "close", autospec=True) as close:
        with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
            with patch("mas.ctl.session.observability.setup_run_observability", side_effect=RuntimeError("no sink")):
                with pytest.raises(RuntimeError, match="no sink"):
                    execute_run_mas(
                        mas,
                        prompt="hello",
                        validate=False,
                        infra_refs=["standard:openai", str(rows)],
                        flavour_spec=resolve_flavour(str(flavour)),
                    )
    close.assert_called_once()


def _agent_file(tmp_path: Path, name: str = "billing") -> Path:
    agent = tmp_path / f"{name}.yaml"
    agent.write_text(
        f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {name}}}\nspec:\n  description: d\n"
        "  context: {role: r}\n  models:\n    - model: gpt-4o-mini\n",
        encoding="utf-8",
    )
    return agent


def _rows_file(tmp_path: Path, **extra: dict) -> Path:
    endpoints = {**_ROWS, **extra}
    return _write(
        tmp_path / "rows.yaml",
        {"apiVersion": "infra/v1", "kind": "Application", "metadata": {"name": "r"}, "spec": {"endpoints": endpoints}},
    )


def test_serve_refuses_an_agent_on_a_chain_that_is_not_served_on_it(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    agent, rows = _agent_file(tmp_path), _rows_file(tmp_path)
    flavour = _flavour(tmp_path, {"bind": {"agent_comm": ["desk-node"], "usage": "connect"}})
    result = CliRunner().invoke(serve_agent_cmd, [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)])
    assert result.exit_code != 0
    assert "Agent 'billing' rides the Flavour chain 'desk-node' but is not served on it" in result.output
    assert "Traceback" not in result.output


def _serve_args(tmp_path: Path, *extra: str, flavour_spec: dict | None = None, agent: Path | None = None) -> list[str]:
    spec = flavour_spec or {"bind": {"agent_comm": ["desk-node"], "usage": "listen"}}
    return [
        str(agent or _agent_file(tmp_path)),
        "--infra-ref",
        str(_rows_file(tmp_path)),
        "--flavour",
        str(_flavour(tmp_path, spec)),
        *extra,
    ]


@pytest.mark.parametrize(
    "bind",
    [
        {"agent_comm": ["desk-node"], "usage": "listen"},
        {"agents": {"billing": {"input": ["desk-node"]}}},  # an input chain needs no usage: listen
        # the input chain serves the agent although its agent_comm chain is connect-only
        {"agent_comm": ["desk-node"], "usage": "connect", "agents": {"billing": {"input": ["desk-node-a2a"]}}},
    ],
)
def test_serve_hosts_an_agent_on_its_chain_until_sigterm_and_tears_down(tmp_path: Path, fake_node, bind: dict) -> None:
    import os
    import signal

    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    instance, recorder = MagicMock(session_id="s1"), MagicMock()
    ignore = lambda *_: None  # noqa: E731 - a SIGTERM that serve does not take must not kill the test run
    outer = signal.signal(signal.SIGTERM, ignore)

    def terminate_once_serving() -> None:
        # serve installs its handler before it starts anything; a SIGTERM sent earlier would reach `ignore` and the
        # serve would wait for ever, so wait for the handler instead of for a time
        deadline = time.monotonic() + 60
        while signal.getsignal(signal.SIGTERM) is ignore and time.monotonic() < deadline:
            time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)

    timer = threading.Thread(target=terminate_once_serving)
    with (
        patch("mas.ctl.cli.commands.serve.instantiate_runtime", return_value=(instance, None)),
        patch("mas.ctl.cli.commands.serve.setup_observability", return_value=recorder),
        patch("mas.ctl.cli.commands.serve.expose_agent") as expose,
        patch.object(ChainHandles, "close", autospec=True, side_effect=ChainHandles.close) as close,
    ):
        timer.start()
        try:
            result = CliRunner().invoke(serve_agent_cmd, _serve_args(tmp_path, flavour_spec={"bind": bind}))
            timer.join()
            restored = signal.getsignal(signal.SIGTERM)
        finally:
            signal.signal(signal.SIGTERM, outer)
    assert result.exit_code == 0, result.output
    expose.assert_not_called()  # the chain listener serves the agent, not an agent_expose URL
    close.assert_called_once()  # a real chain was opened and closed
    recorder.close.assert_called_once()
    instance.stop.assert_called_once()
    assert restored is ignore  # the handlers come back


def test_serve_chain_start_failure_is_a_clean_error_and_closes_what_opened(
    tmp_path: Path, fake_node, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    async def unreachable(self, config: object) -> int:
        raise RuntimeError("node unreachable")

    monkeypatch.setattr(slim_fake.FakeService, "connect_async", unreachable)
    instance, recorder = MagicMock(session_id="s1"), MagicMock()
    with (
        patch("mas.ctl.cli.commands.serve.instantiate_runtime", return_value=(instance, None)),
        patch("mas.ctl.cli.commands.serve.setup_observability", return_value=recorder),
    ):
        result = CliRunner().invoke(serve_agent_cmd, _serve_args(tmp_path))
    assert result.exit_code != 0
    assert "bind.agent_comm 'desk-node'" in result.output
    assert "Traceback" not in result.output
    recorder.close.assert_called_once()
    instance.stop.assert_called_once()


def test_serve_refuses_a_chain_agent_with_a_loop(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    agent = _agent_file(tmp_path)
    agent.write_text(agent.read_text(encoding="utf-8") + "  loop: stdio-harness\n", encoding="utf-8")
    result = CliRunner().invoke(serve_agent_cmd, _serve_args(tmp_path, agent=agent))
    assert result.exit_code != 0
    assert "has spec.loop, which serve cannot host on a Flavour chain" in result.output


@pytest.mark.parametrize("flag", [["--no-control"], ["--control-dir"]])
def test_serve_refuses_control_flags_on_a_chain(tmp_path: Path, flag: list[str]) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    flag = flag + [str(tmp_path / "control")] if flag == ["--control-dir"] else flag
    result = CliRunner().invoke(serve_agent_cmd, _serve_args(tmp_path, *flag))
    assert result.exit_code != 0
    assert "apply to an agent_expose endpoint" in result.output


def test_serve_hosts_an_agent_the_flavour_links_to_an_a2a_server(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    agent, rows = _agent_file(tmp_path, "outage"), _rows_file(tmp_path)
    flavour = _flavour(tmp_path, {"bind": {"agents": {"outage": {"agent_comm": ["outage-server"], "usage": "listen"}}}})
    with patch("mas.ctl.cli.commands.serve.instantiate_runtime", side_effect=SystemExit(7)) as inst:
        result = CliRunner().invoke(serve_agent_cmd, [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)])
    assert result.exit_code == 7, result.output  # got past the endpoint check to instantiation
    resolved = inst.call_args[0][0].resolved_infra
    assert resolved.applications["outage"] == {"protocol": "a2a", "url": "http://127.0.0.1:9003", "usage": ["listen"]}


def test_flavour_list_still_works_and_warns_on_stderr() -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.workspace import FLAVOUR_LIST_WARNING
    from mas.ctl.cli.main import app

    result = CliRunner().invoke(app, ["flavour", "list"])
    assert result.exit_code == 0, result.output
    assert "standard:local" in result.stdout and FLAVOUR_LIST_WARNING not in result.stdout
    assert result.stderr.strip() == FLAVOUR_LIST_WARNING
    assert "deprecated" in FLAVOUR_LIST_WARNING and "--flavour PATH" in FLAVOUR_LIST_WARNING
    assert "bundled names (local, prod, prod-hardened)" in FLAVOUR_LIST_WARNING


# --- every entry point honours bind ------------------------------------------------------------------------------


def _solo(tmp_path: Path, *, bind: dict | None = None) -> tuple[Path, Path, Path]:
    agent = tmp_path / "solo.yaml"
    agent.write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: solo}\nspec:\n  description: d\n"
        "  models:\n    - model: gpt-4o-mini\n",
        encoding="utf-8",
    )
    flavour = _flavour(tmp_path, {"bind": bind or {"agent_comm": ["desk-group"], "usage": ["connect", "listen"]}})
    return agent, _rows_file(tmp_path), flavour


class _Spy:
    """Records what ``open_single_agent_chains`` linked, then lets the real function run."""

    def __init__(self) -> None:
        from mas.ctl.executor import mas_session

        self.real = mas_session.open_single_agent_chains
        self.opened: list = []
        self.links: list[set[str]] = []

    def __call__(self, *args, **kwargs):
        chains = self.real(*args, **kwargs)
        self.opened.append(chains)
        self.links.append({name for handle in chains.values() for name in handle._links})
        return chains


def test_chat_serves_its_agent_on_the_flavour_chain_and_closes_it(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd

    agent, rows, flavour = _solo(tmp_path)
    spy = _Spy()
    turn = MagicMock(
        text="ok", awaiting_hitl=False, responses=[], trace=MagicMock(boundary_errors=[], client_responses=[])
    )
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.cli.commands.chat.instantiate_runtime", return_value=(MagicMock(kernel=None), None)):
            with patch("mas.ctl.cli.commands.chat.SessionController") as controller:
                controller.return_value.run_turn.return_value = turn
                with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                    result = CliRunner().invoke(
                        chat_cmd,
                        [str(agent), "--prompt", "hi", "--no-validate", "-I", "--no-control"]
                        + ["--infra-ref", str(rows), "--flavour", str(flavour)],
                    )
    assert result.exit_code == 0, result.output
    assert spy.links == [{"solo"}]
    assert spy.opened[0] == {}  # closed when the session ended
    # the user's turns take the served agent's turn lock, the one its chain requests take
    assert controller.return_value.turn_guard is spy.opened[0].turn_lock("solo")


def test_chat_closes_the_chain_when_the_exposures_cannot_start(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd

    agent, rows, flavour = _solo(tmp_path)
    spy = _Spy()
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.session.exposure.start_hosted_exposures", side_effect=RuntimeError("port in use")):
            with patch("mas.ctl.cli.commands.chat.instantiate_runtime", return_value=(MagicMock(kernel=None), None)):
                with patch("mas.ctl.cli.commands.chat.SessionController"):
                    with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                        result = CliRunner().invoke(
                            chat_cmd,
                            [str(agent), "--prompt", "hi", "--no-validate", "-I", "--no-control"]
                            + ["--infra-ref", str(rows), "--flavour", str(flavour)],
                        )
    assert isinstance(result.exception, RuntimeError)
    assert spy.links == [{"solo"}]
    assert spy.opened[0] == {}


def test_tui_closes_the_chain_when_the_exposures_cannot_start(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.tui import tui_cmd

    agent, rows, flavour = _solo(tmp_path)
    spy = _Spy()
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.session.exposure.start_hosted_exposures", side_effect=RuntimeError("port in use")):
            with patch("mas.ctl.cli.commands.tui.instantiate_runtime", return_value=(MagicMock(), None)):
                with patch("mas.ctl.cli.commands.tui.setup_observability", return_value=None):
                    with patch("mas.ctl.cli.commands.tui.build_curses_controller", return_value=MagicMock()):
                        result = CliRunner().invoke(
                            tui_cmd, [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)]
                        )
    assert isinstance(result.exception, RuntimeError)
    assert spy.links == [{"solo"}]
    assert spy.opened[0] == {}


def test_chat_with_a_connect_only_usage_serves_nothing(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd

    agent, rows, flavour = _solo(
        tmp_path, bind={"agent_comm": ["desk-group"], "agents": {"solo": {"usage": "connect"}}}
    )
    spy = _Spy()
    turn = MagicMock(
        text="ok", awaiting_hitl=False, responses=[], trace=MagicMock(boundary_errors=[], client_responses=[])
    )
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.cli.commands.chat.instantiate_runtime", return_value=(MagicMock(kernel=None), None)):
            with patch("mas.ctl.cli.commands.chat.SessionController") as controller:
                controller.return_value.run_turn.return_value = turn
                with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                    result = CliRunner().invoke(
                        chat_cmd,
                        [str(agent), "--prompt", "hi", "--no-validate", "-I", "--no-control"]
                        + ["--infra-ref", str(rows), "--flavour", str(flavour)],
                    )
    assert result.exit_code == 0, result.output
    assert spy.links == [set()]


def test_chat_refuses_a_bad_bind_in_one_line(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd

    agent, rows, flavour = _solo(tmp_path, bind={"agent_comm": ["nowhere"]})
    result = CliRunner().invoke(
        chat_cmd,
        [str(agent), "--prompt", "hi", "--no-validate", "-I", "--no-control", "--infra-ref", str(rows)]
        + ["--flavour", str(flavour)],
    )
    assert result.exit_code == 1
    assert "names 'nowhere', which is no Application row" in result.output
    assert "Traceback" not in result.output


def test_tui_serves_its_agent_on_the_flavour_chain_and_closes_it(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.tui import tui_cmd

    agent, rows, flavour = _solo(tmp_path)
    spy = _Spy()
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.cli.commands.tui.instantiate_runtime", return_value=(MagicMock(), None)):
            with patch("mas.ctl.cli.commands.tui.setup_observability", return_value=None):
                with patch("mas.ctl.cli.commands.tui.build_curses_controller", return_value=MagicMock()):
                    with patch("mas.ctl.cli.commands.tui.run_curses_session") as run:
                        result = CliRunner().invoke(
                            tui_cmd, [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)]
                        )
    assert result.exit_code == 0, result.output
    run.assert_called_once()
    assert spy.links == [{"solo"}]
    assert spy.opened[0] == {}


def test_tui_refuses_a_bad_bind_in_one_line(tmp_path: Path) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.tui import tui_cmd

    agent, rows, flavour = _solo(tmp_path, bind={"agent_comm": ["nowhere"]})
    result = CliRunner().invoke(tui_cmd, [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)])
    assert result.exit_code == 1
    assert "names 'nowhere', which is no Application row" in result.output


def test_a_one_agent_benchmark_run_serves_its_agent_on_the_chain(tmp_path: Path) -> None:
    from mas.ctl.benchmark.runner import MasBenchRunner
    from mas.lab.runners.protocol import RunResult

    agent, rows, flavour = _solo(tmp_path)
    spy = _Spy()
    with patch("mas.ctl.benchmark.runner.open_single_agent_chains", side_effect=spy):
        with patch("mas.ctl.benchmark.runner.instantiate_runtime", return_value=(MagicMock(), None)):
            with patch.object(MasBenchRunner, "_run_controller_turns", return_value=RunResult(content="ok")) as turns:
                result = MasBenchRunner().run(
                    "hello",
                    config=yaml.safe_load(agent.read_text(encoding="utf-8")),
                    spec_path=agent,
                    output_dir=tmp_path / "out",
                    infra_refs=[str(rows)],
                    flavour=yaml.safe_load(flavour.read_text(encoding="utf-8")),
                )
    assert result.status == "ok", result.error
    turns.assert_called_once()
    assert spy.links == [{"solo"}]
    assert spy.opened[0] == {}


def test_a_benchmark_run_with_a_bad_bind_fails_with_the_reason(tmp_path: Path) -> None:
    from mas.ctl.benchmark.runner import MasBenchRunner

    agent, rows, flavour = _solo(tmp_path, bind={"agent_comm": ["nowhere"]})
    result = MasBenchRunner().run(
        "hello",
        config=yaml.safe_load(agent.read_text(encoding="utf-8")),
        spec_path=agent,
        output_dir=tmp_path / "out",
        infra_refs=[str(rows)],
        flavour=yaml.safe_load(flavour.read_text(encoding="utf-8")),
    )
    assert result.status == "error"
    assert "names 'nowhere', which is no Application row" in result.error


@pytest.mark.no_secrets
def test_a_benchmark_run_whose_chain_cannot_start_fails_with_the_reason(tmp_path: Path) -> None:
    from mas.ctl.benchmark.runner import MasBenchRunner

    agent, rows, _flavour_path = _solo(tmp_path)
    with patch("mas.ctl.benchmark.runner.instantiate_runtime", return_value=(MagicMock(), None)):
        result = MasBenchRunner().run(
            "hello",
            config=yaml.safe_load(agent.read_text(encoding="utf-8")),
            spec_path=agent,
            output_dir=tmp_path / "out",
            infra_refs=[str(rows)],
            flavour={"spec": {"bind": {"agent_comm": ["desk-node"], "usage": ["connect", "listen"]}}},
        )
    assert result.status == "error"
    assert "secret:slim" in result.error


def test_a_mas_benchmark_run_links_its_agents_and_closes_the_chain(tmp_path: Path) -> None:
    from mas.ctl.benchmark.runner import MasBenchRunner
    from mas.ctl.executor import mas_session
    from mas.lab.runners.protocol import RunResult

    mas, rows, flavour = _desk_files(tmp_path, two=True)
    owners: list = []
    seen: list = []

    def materialize(result, **kw):
        owner = mas_session.materialize_mas_compose(result, **kw)
        owners.append(owner)
        return owner

    def run_turns(self, **kwargs):
        del self, kwargs
        seen.append({name: set(handle._links) for name, handle in owners[-1].stack_handles.items()})
        return RunResult(content="ok")

    with patch("mas.ctl.benchmark.runner.materialize_mas_compose", side_effect=materialize):
        with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
            with patch.object(MasBenchRunner, "_run_controller_turns", run_turns):
                result = MasBenchRunner().run(
                    "hello",
                    config=yaml.safe_load(mas.read_text(encoding="utf-8")),
                    spec_path=mas,
                    output_dir=tmp_path / "out",
                    infra_refs=["standard:openai", str(rows)],
                    flavour=yaml.safe_load(flavour.read_text(encoding="utf-8")),
                )
    assert result.status == "ok", result.error
    assert seen == [{"desk-group": {"triage", "billing"}}]
    assert owners[-1].stack_handles == {}


def test_a_mas_benchmark_run_closes_the_chain_when_the_setup_after_it_fails(tmp_path: Path) -> None:
    from mas.ctl.benchmark.runner import MasBenchRunner
    from mas.ctl.executor import mas_session

    mas, rows, flavour = _desk_files(tmp_path, two=True)
    owners: list = []

    def materialize(result, **kw):
        owner = mas_session.materialize_mas_compose(result, **kw)
        owners.append(owner)
        return owner

    with patch("mas.ctl.benchmark.runner.materialize_mas_compose", side_effect=materialize):
        with patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
            with patch("mas.ctl.session.observability.setup_run_observability", side_effect=RuntimeError("no sink")):
                with pytest.raises(RuntimeError, match="no sink"):
                    MasBenchRunner().run(
                        "hello",
                        config=yaml.safe_load(mas.read_text(encoding="utf-8")),
                        spec_path=mas,
                        output_dir=tmp_path / "out",
                        infra_refs=["standard:openai", str(rows)],
                        flavour=yaml.safe_load(flavour.read_text(encoding="utf-8")),
                    )
    assert owners and owners[-1].stack_handles == {}


@pytest.mark.parametrize("command", ["chat", "tui"])
def test_a_chain_that_cannot_start_is_one_error_line_and_exit_one(tmp_path: Path, command: str) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd
    from mas.ctl.cli.commands.tui import tui_cmd
    from mas.ctl.executor.stacks import ChainStartError

    agent, rows, flavour = _solo(tmp_path)
    args = [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour)]
    if command == "chat":
        args += ["--prompt", "hi", "--no-validate", "-I", "--no-control"]
    with patch("mas.ctl.cli.chains.open_single_agent_chains", side_effect=ChainStartError("node is down")):
        with patch(f"mas.ctl.cli.commands.{command}.instantiate_runtime", return_value=(MagicMock(kernel=None), None)):
            with patch(f"mas.ctl.cli.commands.{command}.setup_observability", return_value=None):
                with patch("mas.ctl.cli.commands.chat.SessionController"):
                    with patch("mas.ctl.cli.commands.tui.build_curses_controller", return_value=MagicMock()):
                        result = CliRunner().invoke(chat_cmd if command == "chat" else tui_cmd, args)
    assert result.exit_code == 1
    assert "error: node is down" in result.output
    assert "Traceback" not in result.output


# --- the steps of bind_flavour, one by one ----------------------------------------------------------------------


def test_planned_chains_names_each_chain_and_marks_direct_links() -> None:
    from mas.ctl.infra.bind import _planned_chains

    wheres = {"bind.agent_comm": ["desk-node", "desk-a2a"], "bind.agents.outage.agent_comm": ["outage-server"]}
    raw, direct = _planned_chains(wheres, _rows(), known=_DESK)
    assert [layer["row"] for layer in raw["bind.agent_comm"]] == ["desk-node", "desk-a2a"]
    assert direct == {"bind.agents.outage.agent_comm"}


@pytest.mark.parametrize(
    ("wheres", "message"),
    [
        ({"bind.agent_comm": ["triage"]}, "also an agent of this session"),
        ({"bind.agent_comm": ["nowhere"]}, "which is no Application row"),
        ({"bind.agent_comm": ["desk-a2a"]}, "must be a transport"),
        ({"bind.agent_comm": ["outage-server"]}, "link to one agent's own url"),
        ({"bind.agent_comm": ["agent-hub"]}, "usage listen: the http transport only connects"),
    ],
)
def test_planned_chains_refuses(wheres: dict, message: str) -> None:
    from mas.ctl.infra.bind import _planned_chains

    rows = _rows(triage={"protocol": "a2a", "url": "http://127.0.0.1:1"}, **{"agent-hub": {**_ROWS["agent-hub"]}})
    rows["agent-hub"]["usage"] = _BOTH
    with pytest.raises(BindError, match=message):
        _planned_chains(wheres, rows, known=_DESK)


@pytest.mark.parametrize(
    ("row", "entries", "message"),
    [
        ({"protocol": "a2a"}, {}, "needs url"),
        ({"protocol": "a2a", "url": "http://127.0.0.1:1"}, {"outage": {}}, "cannot also link it"),
    ],
)
def test_an_agent_keyed_row_is_checked(row: dict, entries: dict, message: str) -> None:
    from mas.ctl.infra.bind import _check_agent_keyed_row

    with pytest.raises(BindError, match=message):
        _check_agent_keyed_row("outage", row, entries)
    _check_agent_keyed_row("outage", {"protocol": "a2a", "url": "http://127.0.0.1:1"}, {})
    # a harness binding links nothing, so it may sit beside the row; every other entry may not
    _check_agent_keyed_row(
        "outage", {"protocol": "a2a", "url": "http://127.0.0.1:1"}, {"outage": {"harness_only": True}}
    )


def test_an_agent_on_a_chain_is_checked_for_its_id_and_its_usage() -> None:
    from mas.ctl.infra.bind import _check_agent_on_chain, _for_agent, _row_layers

    chain = _for_agent(_row_layers("desk-node", _rows(), "bind.agent_comm"), "triage", {}, "bind.agents.triage")
    _check_agent_on_chain("triage", chain, ["connect", "listen"])
    with pytest.raises(BindError, match="cannot ride row 'desk-node'"):
        _check_agent_on_chain("tri.age", chain, ["connect"])
    chain[0]["usage"] = ["connect"]
    with pytest.raises(BindError, match="usage listen is not a capability of row 'desk-node'"):
        _check_agent_on_chain("triage", chain, ["connect", "listen"])


def test_two_chains_on_one_bottom_row_are_refused() -> None:
    from mas.ctl.infra.bind import _refuse_shared_bottoms

    bottom = {"type": "slim", "params": {"identity": "a/b/c"}, "row": "node"}
    _refuse_shared_bottoms({"x": [{**bottom, "chain": "node"}], "y": [{**bottom, "chain": "node"}]})  # one chain
    with pytest.raises(BindError, match="also the bottom of another chain"):
        _refuse_shared_bottoms({"x": [{**bottom, "chain": "node+a"}], "y": [{**bottom, "chain": "node+b"}]})


@pytest.mark.parametrize("command", ["chat", "tui", "serve"])
def test_a_relative_flavour_path_names_the_file_from_the_shell_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """These commands change into the manifest's directory; the Flavour path is still read from where it was typed."""
    from click.testing import CliRunner
    from mas.ctl.cli.commands.chat import chat_cmd
    from mas.ctl.cli.commands.serve import serve_agent_cmd
    from mas.ctl.cli.commands.tui import tui_cmd

    (tmp_path / "agents").mkdir()
    agent = _agent_file(tmp_path / "agents", "solo")
    rows = _rows_file(tmp_path)
    _flavour(tmp_path, {"bind": {"agent_comm": ["nowhere"]}})
    monkeypatch.chdir(tmp_path)
    cmd = {"chat": chat_cmd, "tui": tui_cmd, "serve": serve_agent_cmd}[command]
    extra = ["--prompt", "hi", "--no-validate", "-I", "--no-control"] if command == "chat" else []
    result = CliRunner().invoke(cmd, [str(agent), *extra, "--infra-ref", str(rows), "--flavour", "desk.yaml"])
    assert result.exit_code != 0
    assert "names 'nowhere', which is no Application row" in result.output  # the file was found and read


def test_a_flavour_overlay_can_patch_bind(tmp_path: Path) -> None:
    from mas.ctl.validate import validate_data

    overlay = {
        "apiVersion": "mas/v1",
        "kind": "Overlay",
        "metadata": {"name": "front-desk"},
        "spec": {"target": {"kind": "Flavour"}, "patch": {"bind": {"agents": {"billing": {"usage": "connect"}}}}},
    }
    assert validate_data(overlay, kind="overlay").ok
    overlay["spec"]["patch"]["bind"]["agents"]["billing"]["usage"] = "serve"
    assert not validate_data(overlay, kind="overlay").ok


# --- one turn at a time per served agent ------------------------------------------------------------------------


async def test_a_served_agent_runs_one_turn_per_context_and_waits_for_the_users_turn(fake_node) -> None:
    from mas.ctl.executor.stacks import ChainHandles, chain_links
    from mas.runtime.boundary.agentcomm.protocol import SendContext

    resolved = _bind({"agent_comm": ["desk-node"], "usage": ["connect", "listen"]}, agents=["a", "b", "c"])
    running: list[str] = []
    peak = [0]

    async def run_turn(agent_id: str, task: str, *_args: object) -> str:
        running.append(agent_id)
        peak[0] = max(peak[0], running.count("b"))
        await asyncio.sleep(0.3)
        running.remove(agent_id)
        return f"{agent_id}:{task}"

    handles = ChainHandles()
    try:
        _handlers, routes = chain_links(
            None,
            resolved,
            run_turn=run_turn,
            local_ids=["a", "b", "c"],
            handles=handles,
            peers={"a": {"b"}, "c": {"b"}},
        )
        # two delegations are two contexts of b: they run side by side
        replies = await asyncio.gather(
            routes["a"]["b"].handler.asend("b", "a"), routes["c"]["b"].handler.asend("b", "c")
        )
        assert sorted(replies) == ["b:a", "b:c"]
        assert peak[0] == 2
        # two sends that keep the sender's context are one context of b: one turn at a time
        peak[0] = 0
        asks = [routes[who]["b"].handler.asend("b", who, context=SendContext(intent="ask")) for who in ("a", "c")]
        assert len(await asyncio.gather(*asks)) == 2
        assert peak[0] == 1

    finally:
        handles.close()


async def test_a_busy_peer_raises_peer_busy_when_the_plugin_says_so() -> None:
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost
    from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
    from mas.runtime.boundary.agentcomm.protocol import PeerBusy
    from mas.runtime.boundary.receive_api import Envelope

    busy = threading.Event()
    release = threading.Event()

    def run(text: str) -> str:
        if text == "first":
            busy.set()
            assert release.wait(2)
        return text

    host = ReceiveHost(SessionTurnMailbox(), plugin=OnDelegation(when_busy="busy"))
    host.bind("b", "s1", run)

    def first() -> str:
        return host.put(Envelope(id="1", session="s1", sender="a", recipient="b", sent_at=1.0, body="first"))

    def second() -> str:
        return host.put(Envelope(id="2", session="s1", sender="c", recipient="b", sent_at=1.0, body="late"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        assert busy.wait(2)
        b = pool.submit(second)
        with pytest.raises(PeerBusy):
            b.result(timeout=3)
        release.set()
        assert a.result(timeout=3) == "first"


async def test_a_connect_only_link_answers_no_request(fake_node) -> None:
    from mas.ctl.executor.stacks import ChainHandles, chain_links
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError

    resolved = _bind(
        {"agent_comm": ["desk-node"], "usage": ["connect", "listen"], "agents": {"b": {"usage": "connect"}}},
        agents=["a", "b"],
    )
    handles = ChainHandles()
    try:
        _handlers, routes = chain_links(
            None,
            resolved,
            run_turn=lambda agent_id, task, *_: asyncio.sleep(0, f"{agent_id}:{task}"),
            local_ids=["a", "b"],
            handles=handles,
            peers={"a": {"b"}, "b": {"a"}},
        )
        assert (await routes["b"]["a"].handler.asend("a", "hi")) == "a:hi"  # a is served here
        with pytest.raises(AgentCommError, match="the agent is not served on this link"):
            await routes["a"]["b"].handler.asend("b", "hi")  # b only sends on this chain: nobody here runs its turn
    finally:
        handles.close()


async def test_a_user_turn_holds_the_turn_guard_while_it_runs() -> None:
    from mas.ctl.session.controller import SessionController
    from mas.ctl.session.turn_guard import TurnGuard

    guard = TurnGuard("b")
    controller = SessionController(instance=MagicMock(), display=MagicMock(), turn_guard=guard)
    held: list[bool] = []

    async def turn(*_args: object, **_kwargs: object) -> str:
        held.append(guard._lock.locked())
        return "ok"

    controller._arun_turn_guarded = turn  # type: ignore[method-assign]
    assert (await controller.arun_turn("hello")) == "ok"
    assert held == [True]
    assert not guard._lock.locked()  # released after the turn


def test_a_bundled_flavour_name_is_never_a_file_in_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mas.ctl.session.flavour import FlavourError, flavour_argument, resolve_flavour

    monkeypatch.chdir(tmp_path)
    (tmp_path / "local").write_text("not a flavour", encoding="utf-8")
    (tmp_path / "desk").write_text("not a flavour", encoding="utf-8")
    assert resolve_flavour("local") == resolve_flavour(None)
    assert flavour_argument("local") == "local"
    with pytest.raises(FlavourError, match="not supported yet"):
        resolve_flavour("desk")  # a bare word is a name, not the file next to it
    with pytest.raises(FlavourError, match="is not a kind: Flavour document"):
        resolve_flavour("./desk")  # a path separator makes it a path


def test_a_flavour_override_with_url_userinfo_is_refused_and_the_secret_is_not_shown() -> None:
    # Application rows are checked by the infra loader; a Flavour override is checked by bind_flavour.
    override = {"desk-node": {"url": "https://user:pw@hub.example.test/a2a"}}
    with pytest.raises(BindError, match="url") as err:
        _bind({"agent_comm": ["desk-node"], "agents": {"billing": {"params": override}}})
    assert "pw" not in str(err.value)


async def test_a_waiter_that_is_cancelled_does_not_leave_the_turn_guard_held() -> None:
    from mas.ctl.session.turn_guard import TurnGuard

    guard = TurnGuard("b", wait_s=5)
    gate = asyncio.Event()

    async def holder() -> None:
        async with guard.ahold():
            await gate.wait()

    async def waiter() -> None:
        async with guard.ahold():
            return None

    held = asyncio.create_task(holder())
    await asyncio.sleep(0.02)
    cancelled = asyncio.create_task(waiter())
    await asyncio.sleep(0.02)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    gate.set()
    await held
    await asyncio.sleep(0.05)
    assert not guard._lock.locked()
    async with guard.ahold():  # and the next turn gets in
        pass


# --- an agent run alone reaches the peers its own spec declares -------------------------------------------------


def _alone(agent_id: str, peers: list, resolved: ResolvedInfra, tmp_path: Path) -> list[dict]:
    """``open_single_agent_chains`` for one agent with no MAS: the delegation wiring it asks for."""
    from mas.ctl.executor.mas_session import open_single_agent_chains

    manifest = {"metadata": {"name": agent_id}, "spec": {"communication": {"peers": peers}}}
    wired: list[dict] = []
    instance = SimpleNamespace(driver=SimpleNamespace(engine=MagicMock(inner=None)))
    with patch("mas.ctl.executor.mas_session.make_workflow_send", return_value=lambda *a, **k: "ok"):
        with patch(
            "mas.ctl.executor.mas_session.wire_entry_engine_delegation", side_effect=lambda e, *a, **k: wired.append(k)
        ):
            handles = open_single_agent_chains(instance, agent_id, resolved, manifest=manifest, manifest_dir=tmp_path)
    handles.close()
    return wired


def test_a_peer_the_flavour_binds_to_a_chain_is_reached_with_no_mas(tmp_path: Path, fake_node) -> None:
    del fake_node
    resolved = _bind(
        {"agent_comm": ["desk-node"], "usage": "connect"},
        agents=["triage", "billing"],
    )
    (wired,) = _alone("triage", ["billing"], resolved, tmp_path)
    assert wired["entry_agent_id"] == "triage" and wired["peers"] == ["billing"]
    assert wired["routes"]["billing"].handler is wired["comm"]


def test_a_peer_the_flavour_binds_to_an_endpoint_row_is_reached_with_no_mas(tmp_path: Path) -> None:
    resolved = _bind(
        {"agents": {"outage": {"agent_comm": ["outage-server"], "usage": "connect"}}},
        agents=["triage", "outage"],
    )
    (wired,) = _alone("triage", [{"id": "outage"}], resolved, tmp_path)
    assert wired["peers"] == ["outage"]
    assert wired["routes"]["outage"].kind == "a2a"


def test_a_declared_peer_the_flavour_does_not_bind_is_warned_and_left_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    resolved = _bind(
        {"agents": {"outage": {"agent_comm": ["outage-server"], "usage": "connect"}}},
        agents=["triage", "outage", "billing"],
    )
    (wired,) = _alone("triage", ["outage", "billing"], resolved, tmp_path)
    assert wired["peers"] == ["outage"]
    assert "declares peer 'billing'" in caplog.text


def test_an_agent_with_no_peer_and_no_chain_opens_nothing(tmp_path: Path) -> None:
    assert _alone("triage", [], ResolvedInfra(), tmp_path) == []


def test_the_flavour_can_bind_a_peer_that_only_the_agent_spec_names() -> None:
    from mas.ctl.cli.chains import bind_or_exit

    manifest = {"metadata": {"name": "triage"}, "spec": {"communication": {"peers": ["outage", "triage"]}}}
    flavour = {"bind": {"agents": {"outage": {"agent_comm": ["outage-server"], "usage": "connect"}}}}
    resolved = bind_or_exit(ResolvedInfra(applications=_rows()), flavour, agent_id="triage", manifest=manifest)
    assert resolved.applications["outage"]["protocol"] == "a2a"
    with pytest.raises(SystemExit):  # the same Flavour names an agent this session does not have
        bind_or_exit(ResolvedInfra(applications=_rows()), flavour, agent_id="triage", manifest=None)


def test_a_plus_row_is_the_layers_it_names_top_first_with_its_params_on_the_bottom() -> None:
    node = {k: v for k, v in _NODE.items() if k != "protocol"}
    rows = _rows(desk={"protocol": "a2a+slim", **node})
    resolved = _bind({"agent_comm": ["desk"]}, rows=rows)
    chain = resolved.agent_chains["triage"]
    assert [layer["type"] for layer in chain] == ["slim", "a2a-rpc"]
    assert [layer["row"] for layer in chain] == ["desk", "desk"]
    from mas.runtime.secrets.ref import parse_secret_ref

    assert chain[0]["params"] == {
        "url": "http://127.0.0.1:46357",
        "identity": "acme/lab/desk",
        "secret": parse_secret_ref({"secret": "slim"}, field="secret"),
    }
    assert chain[1]["params"] == {}
    assert "desk" not in resolved.applications


def test_a_plus_row_puts_card_fields_on_the_layer_above() -> None:
    node = {k: v for k, v in _NODE.items() if k != "protocol"}
    rows = _rows(desk={"protocol": "a2a+slim", **node, "description": "bills", "version": "9", "skills": ["invoice"]})
    resolved = _bind({"agent_comm": ["desk"]}, rows=rows)
    chain = resolved.agent_chains["triage"]
    assert "description" not in chain[0]["params"]
    assert "version" not in chain[0]["params"]
    assert "skills" not in chain[0]["params"]
    assert chain[1]["params"] == {"description": "bills", "version": "9", "skills": ["invoice"]}


def test_a_plus_row_is_the_same_chain_as_two_rows() -> None:
    node = {k: v for k, v in _NODE.items() if k != "protocol"}
    plus = _bind({"agent_comm": ["desk"]}, rows=_rows(desk={"protocol": "a2a+slim", **node}))
    two = _bind({"agent_comm": ["desk-node", "desk-a2a"]})
    assert [(layer["type"], layer["params"]) for layer in plus.agent_chains["triage"]] == [
        (layer["type"], layer["params"]) for layer in two.agent_chains["triage"]
    ]


@pytest.mark.parametrize("protocol", ["a2a+", "+slim", "a2a++slim"])
def test_a_plus_row_with_an_empty_part_is_refused(protocol: str) -> None:
    with pytest.raises(BindError, match="has an empty part"):
        _bind({"agent_comm": ["desk"]}, rows=_rows(desk={"protocol": protocol, "url": "http://127.0.0.1:1"}))


def test_a_plus_row_that_puts_a_layer_at_the_bottom_is_refused() -> None:
    with pytest.raises(BindError, match="is a transport; only the first layer can be one"):
        _bind({"agent_comm": ["desk"]}, rows=_rows(desk={"protocol": "slim+a2a"}))


def test_a2a_plus_grpc_stays_the_a2a_plugin() -> None:
    from mas.ctl.infra.bind import _protocol_parts

    assert _protocol_parts("a2a+grpc", "outage") == ["a2a+grpc"]
    assert _protocol_parts("a2a+slim", "desk") == ["a2a", "slim"]
    rows = _rows(**{"outage-grpc": {"protocol": "a2a+grpc", "url": "http://127.0.0.1:9003", "usage": ["connect"]}})
    resolved = _bind(
        {"agents": {"outage": {"agent_comm": ["outage-grpc"], "usage": "connect"}}},
        rows=rows,
        agents=["triage", "outage"],
    )
    assert resolved.applications["outage"]["protocol"] == "a2a+grpc"
    assert "outage" not in resolved.agent_chains


async def test_only_a_request_on_the_input_chain_is_a_user_turn_whatever_the_sender_put_in_the_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mas.ctl.executor.stacks import INPUT_FIELD, chain_links
    from mas.library.standard.lib.stack.handle import StackHandle
    from mas.runtime.boundary.agentcomm.protocol import bound_inbound
    from mas.runtime.registry import get_registry

    seen: list[Any] = []

    class Host:
        fallback_session = "s"

        async def aput(self, env: Any, **_kw: Any) -> str:
            seen.append(env)
            return "ok"

    turns: list[Any] = []
    link = StackHandle.link

    def spy(self: StackHandle, agent_id: str, run_turn: Any = None) -> Any:
        if run_turn is not None:
            turns.append(run_turn)
        return link(self, agent_id, run_turn=run_turn)

    monkeypatch.setattr(StackHandle, "link", spy)
    rows = _rows(**{"desk-in": {"protocol": "local-group", "identity": "acme/lab/in", "usage": _BOTH}})
    resolved = _bind(
        {"agent_comm": ["desk-group"], "usage": _BOTH, "agents": {"triage": {"input": ["desk-in"]}}},
        agents=["triage", "billing"],
        rows=rows,
    )
    handles = ChainHandles()
    handles.hosts["triage"] = Host()
    try:
        chain_links(
            get_registry(),
            resolved,
            run_turn=MagicMock(),
            local_ids=["triage"],
            handles=handles,
            peers={"triage": {"billing"}},
        )
        assert len(turns) == 2  # the agent_comm link, then the input link
        for turn in turns:  # a peer that sends the label itself, and one that names itself
            with bound_inbound(sender="peer", fields={INPUT_FIELD: "user", "x.acme.k": "v"}):
                await turn("triage", "hello")
    finally:
        handles.close()
    from_peer, from_input = seen
    assert INPUT_FIELD not in from_peer.fields and from_peer.fields["x.acme.k"] == "v"
    assert from_input.fields[INPUT_FIELD] == "user" and from_input.fields["x.acme.k"] == "v"
    assert from_peer.sender == from_input.sender == "peer"


def test_params_keyed_by_a_row_reach_the_input_chain_and_the_agent_comm_chain() -> None:
    resolved = _bind(
        {
            "agent_comm": ["desk-node"],
            "agents": {
                "triage": {
                    "input": ["desk-node-a2a", "desk-a2a"],
                    "params": {
                        "desk-node-a2a": {"identity": "acme/in/{agent}", "secret": {"secret": "slim"}},
                        "desk-node": {"identity": "acme/peer/{agent}", "secret": {"secret": "slim"}},
                    },
                }
            },
        }
    )
    assert resolved.agent_input_chains["triage"][0]["params"]["identity"] == "acme/in/triage"
    assert resolved.agent_chains["triage"][0]["params"]["identity"] == "acme/peer/triage"
    with pytest.raises(BindError, match="params names 'desk-group', which is not a row"):
        _bind({"agents": {"triage": {"input": ["desk-node-a2a"], "params": {"desk-group": {"identity": "x"}}}}})


def test_params_alone_are_fine_with_an_input_chain_and_usage_alone_says_what_it_applies_to() -> None:
    resolved = _bind(
        {
            "agents": {
                "triage": {
                    "input": ["desk-node"],
                    "params": {"desk-node": {"identity": "acme/in/triage", "secret": {"secret": "slim"}}},
                }
            }
        }
    )
    assert resolved.agent_input_chains["triage"][0]["params"]["identity"] == "acme/in/triage"
    with pytest.raises(BindError, match="usage applies to agent_comm, and this agent has none; the input chain is"):
        _bind({"agents": {"triage": {"input": ["desk-node"], "usage": "listen"}}})
    with pytest.raises(BindError, match="has usage or params but no chain: set agent_comm"):
        _bind({"agents": {"triage": {"usage": "listen"}}})


def test_an_agent_with_only_an_input_chain_satisfies_require_usage() -> None:
    bound = bind_flavour(
        ResolvedInfra(applications=_rows()),
        {"bind": {"agents": {"triage": {"input": ["desk-node"]}}}, "require_usage": True},
        agent_ids=["triage"],
    )
    assert "triage" in bound.agent_input_chains
    with pytest.raises(BindError, match="require_usage: agent 'billing' has no bind chain"):
        bind_flavour(
            ResolvedInfra(applications=_rows()),
            {"bind": {"agents": {"triage": {"input": ["desk-node"]}}}, "require_usage": True},
            agent_ids=["triage", "billing"],
        )


def test_a_chain_row_names_the_agentbridge_task_layer_and_its_params() -> None:
    rows = _rows(
        **{
            "desk-id": {"protocol": "identity", "identity": "ab", "usage": _BOTH},
            "desk-task": {"protocol": "agentbridge-task", "pattern": "Development", "epoch": 2, "usage": _BOTH},
        }
    )
    flavour = {"bind": {"agent_comm": ["desk-node", "desk-a2a", "desk-id", "desk-task"]}}
    record = {"id": "ab", "scheme": "agentbridge", "params": {}}
    resolved = bind_flavour(ResolvedInfra(applications=rows, identities={"ab": record}), flavour, agent_ids=_DESK)
    chain = resolved.agent_chains["triage"]
    assert [layer["type"] for layer in chain] == ["slim", "a2a-rpc", "identity", "agentbridge-task"]
    assert chain[3]["params"] == {"pattern": "Development", "epoch": 2}
