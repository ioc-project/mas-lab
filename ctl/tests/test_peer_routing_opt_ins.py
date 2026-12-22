#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The manifest switches of agent-comm routing: ``spec.agency.discover_peers`` and a ``fallback`` step for sends."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.executor.mas_session import (
    best_peer_routes,
    discover_peer_agents,
    send_fallback_params,
    wire_peer_delegation,
)
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.registry import get_registry
from mas.runtime.registry.agent_comm_routes import AgentCommRoute
from test_mas_session import _materialized_with_agents  # noqa: I001


class Link:
    USES = frozenset({"delegation.send_wait"})

    def __init__(self, answer: str = "", fail: BaseException | None = None) -> None:
        self.answer, self.fail, self.calls = answer, fail, 0

    async def asend(self, target_agent_id: str, task: str, **_: object) -> str:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.answer


class Lister(Link):
    def __init__(self, agents: list[str]) -> None:
        super().__init__()
        self.agents = agents

    async def alist_agents(self) -> list[str]:
        return self.agents


def _local() -> LocalAgentComm:
    return LocalAgentComm(lambda *_: asyncio.sleep(0, "local"))


_INFRA = """\
apiVersion: infra/v1
kind: LLMProxy
metadata: {name: gw}
spec:
  protocol: openai
  proxy: {api_base: "https://gw.example/v1", api_key: {secret: gw}}
  models:
    allowed: [m]
"""
_BUNDLE = """\
apiVersion: infra/v1
kind: InfraBundle
metadata: {name: bundle}
spec:
  includes: [gateway.yaml]
  pipeline:
    - {layer: fallback, for: [send], params: {max_routes: 1, on: [unavailable]}}
"""


def test_a_fallback_step_for_sends_reaches_the_resolved_infra(tmp_path: Path) -> None:
    (tmp_path / "gateway.yaml").write_text(_INFRA, encoding="utf-8")
    path = tmp_path / "bundle.yaml"
    path.write_text(_BUNDLE, encoding="utf-8")
    infra = resolve_infra_refs([str(path)], anchor=tmp_path)
    assert send_fallback_params(infra) == {"max_routes": 1, "on": ["unavailable"]}
    assert send_fallback_params(ResolvedInfra()) is None


async def test_the_params_of_the_step_limit_the_links_a_send_tries() -> None:
    first, second = Link(fail=ConnectionRefusedError("refused")), Link("from mcp")
    peers = {"ops": [AgentCommRoute("ops", "a2a", first), AgentCommRoute("ops", "mcp", second, 10)]}
    for params, expected in (({"max_routes": 1}, ("refused", 0)), (None, ("from mcp", 1))):
        first.calls = second.calls = 0
        routes = best_peer_routes(peers, _local(), [], fallback=params)
        assert routes["ops"].fallback == params
        tool = SendTool(comm=_local(), routes=routes, allowed_peers=["ops"])
        text = await tool.asend("ops", "do it")
        assert (expected[0] in text, second.calls) == (True, expected[1])


async def test_a_send_tool_attribute_wins_over_the_params_of_the_route() -> None:
    first, second = Link(fail=ConnectionRefusedError("refused")), Link("from mcp")
    peers = {"ops": [AgentCommRoute("ops", "a2a", first), AgentCommRoute("ops", "mcp", second, 10)]}
    routes = best_peer_routes(peers, _local(), [], fallback={"max_routes": 1})
    tool = SendTool(comm=_local(), routes=routes, allowed_peers=["ops"])
    tool.fallback = {"max_routes": 2}
    assert await tool.asend("ops", "do it") == "from mcp"


def test_the_discovery_scan_asks_each_distinct_link_once() -> None:
    shared = Lister(["ops", "billing"])
    peers = {
        "a": AgentCommRoute("a", "a2a", shared),
        "b": AgentCommRoute("b", "a2a", shared),
        "c": AgentCommRoute("c", "mcp", Link()),  # cannot list: stays a wildcard
    }
    found = discover_peer_agents(get_registry(), peers)
    answered = {provider: names for provider, (_link, names) in found.items()}
    assert answered == {"a2a:a": ("billing", "ops"), "mcp:c": ()}


def _wire(tmp_path: Path, agency: dict, peers: dict) -> dict:
    remote = AgentCommRoute("remote-peer", "a2a", Link())
    materialized = _materialized_with_agents(["moderator", "schedule_agent", "concierge_agent"], tmp_path)
    materialized.compose.mas_config.setdefault("spec", {})["agency"] = agency
    materialized.compose.resolved_infra = ResolvedInfra(
        applications={"remote-peer": {"url": "http://127.0.0.1:9", "usage": "connect"}}
    )
    seen: dict = {}

    def capture(engine, *a, **k):
        seen.update(k.get("routes") or {})

    with patch(
        "mas.ctl.executor.mas_session.load_agent_manifest_from_bind",
        side_effect=lambda bind, agent_id: {"metadata": {"name": agent_id}, "spec": {}},
    ):
        with patch("mas.ctl.executor.mas_session.wire_entry_engine_delegation", side_effect=capture):
            with patch("mas.ctl.executor.mas_session.direct_peer_routes", return_value={"remote-peer": remote}):
                with patch("mas.ctl.executor.mas_session.discover_peer_agents", **peers) as scan:
                    wire_peer_delegation(materialized, entry_id="moderator", already_wired=set())
    seen["__scan_calls__"] = scan.call_count
    return seen


def test_peers_are_not_scanned_unless_the_manifest_switch_is_on(tmp_path: Path) -> None:
    seen = _wire(tmp_path, {"agents": [{"id": "remote-peer"}]}, {"return_value": {}})
    assert seen["__scan_calls__"] == 0


def test_with_the_switch_on_a_discovered_agent_becomes_a_route(tmp_path: Path) -> None:
    link = AgentCommRoute("remote-peer", "a2a", Link())
    found = {"a2a:remote-peer": (link, ("analyst",))}
    seen = _wire(tmp_path, {"agents": [{"id": "remote-peer"}], "discover_peers": True}, {"return_value": found})
    assert seen["__scan_calls__"] == 1
    assert seen["analyst"].kind == "a2a" and seen["analyst"].agent_id == "analyst"
    assert "remote-peer" in seen


def test_a_failed_scan_leaves_the_manifest_routes() -> None:
    class Boom:
        async def alist_agents(self) -> list[str]:
            raise RuntimeError("down")

    peers = {"a": AgentCommRoute("a", "a2a", Boom())}
    found = discover_peer_agents(get_registry(), peers)  # a failed scan is logged, never raised
    assert found == {}
