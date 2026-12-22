#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A send to a group name with intent ``publish`` puts one item in the inbox of each member the sender can reach.

Each test compiles a real MAS document (authored ``agency.groups``, or a topology that publishes groups), opens the
session's links the way every entry point does, and sends as each agent. The members are the ones mas-ctl compiled
into the agent's spec, so a topology that links the sender to a group is what lets it publish to it. Each test runs
with the default link and with a Flavour chain (an agent that sends over a chain holds a stack link).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.executor.mas_session import open_session_comm
from mas.ctl.executor.stacks import ChainHandles
from mas.ctl.infra.bind import bind_flavour
from mas.ctl.manifest.agency_groups import expand_agency_groups
from mas.ctl.manifest.mas_agent_merge import compile_agent_spec
from mas.library.standard.lib.comm.group_send import GroupSend
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.registry import get_registry
from mas.runtime.secrets import prepare_manifest

SESSION = "s1"


def _mas(spec: dict[str, Any]) -> dict[str, Any]:
    spec = dict(spec)
    agents = [{"id": a, "ref": f"./{a}.yaml"} for a in spec.pop("agents")]
    if spec.pop("workers", 0):
        agents.append({"id": "worker", "ref": "./w.yaml", "count": 3})
    spec["agency"] = {"agents": agents, **spec.get("agency", {})}
    return {"apiVersion": "mas/v1", "kind": "MAS", "metadata": {"name": "m"}, "spec": spec}


AUTHORED = {
    "agents": ["a", "b", "c", "d"],
    "agency": {"groups": {"team": ["a", "b", "c"]}},
    "workflow": {"entry": "a", "nodes": [{"id": "a", "delegates_to": ["b", "c"]}]},
}
TOPOLOGY = {"agents": ["boss"], "workers": 3, "topology": {"kind": "star", "params": {"hub": "boss"}}}


class _Session:
    """One opened session: each agent's compiled spec, its link and its ``post`` tool."""

    def __init__(self, doc: dict[str, Any], chain: bool) -> None:
        self.mas = expand_agency_groups(_mas(doc))
        self.ids = [r["id"] for r in self.mas["spec"]["agency"]["agents"]]
        self.specs: dict[str, dict[str, Any]] = {}
        for agent in self.ids:
            manifest: dict[str, Any] = {
                "metadata": {"name": agent},
                "spec": {"communication": {"receive_api": "inbox"}},
            }
            compile_agent_spec(manifest, self.mas["spec"]["workflow"], agent_id=agent, mas=self.mas)
            self.specs[agent] = manifest["spec"]
        resolved = ResolvedInfra()
        if chain:
            rows = prepare_manifest(
                {"fabric": {"protocol": "local-group", "identity": "acme/lab/mas", "usage": ["connect", "listen"]}}
            )
            resolved = bind_flavour(
                ResolvedInfra(applications=rows),
                {"bind": {"agent_comm": ["fabric"], "usage": ["connect", "listen"]}},
                agent_ids=self.ids,
            )
        self.handles = ChainHandles()
        self.comms = open_session_comm(
            get_registry(),
            resolved,
            self.mas,
            run_turn=lambda *a: "",
            local_ids=self.ids,
            handles=self.handles,
            session_id=SESSION,
        )
        for agent in self.ids:
            self.handles.host_of(agent).bind(agent, SESSION, lambda text: text)

    async def send(self, agent: str, group: str, text: str = "hi", intent: str = "publish") -> str:
        spec = self.specs[agent]
        comm = self.comms.comm_for(agent)
        peers = [p["id"] for p in spec["communication"]["peers"]]
        ctx = SimpleNamespace(
            agent_id=agent,
            manifest={"metadata": {"name": agent}, "spec": spec},
            agent_comm=comm,
            agent_comm_routes=self.comms.chain_routes.get(agent),
            delegation_peer_descriptions=None,
            send_peer_descriptions=None,
            session_id=SESSION,
        )
        return await SendTool(comm=comm, allowed_peers=peers).asend(group, text, intent=intent, ctx=ctx)

    def inbox(self, agent: str) -> list[Any]:
        return [i.envelope for i in self.handles.host_of(agent).mailbox.queue.pending(SESSION, agent_id=agent)]

    def close(self) -> None:
        self.handles.close()


@pytest.fixture(params=[False, True], ids=["default-link", "flavour-chain"])
def chain(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


def _senders(env: list[Any]) -> list[tuple[str, str]]:
    return [(e.sender.split("/")[-1], e.intent) for e in env]


async def test_a_member_publishes_to_its_group_and_the_peers_that_are_members_get_one_item_each(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        await s.send("a", "team")
        assert _senders(s.inbox("b")) == [("a", "publish")]
        assert _senders(s.inbox("c")) == [("a", "publish")]
        assert s.inbox("a") == [] and s.inbox("d") == []
    finally:
        s.close()


async def test_an_agent_that_does_not_have_the_group_delivers_nothing(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        await s.send("d", "team")  # d is not linked to the group's members, so nobody gets it
        await s.send("a", "nobody")
        assert all(s.inbox(a) == [] for a in s.ids)
    finally:
        s.close()


async def test_a_group_the_topology_publishes_works_like_an_authored_one(chain: bool) -> None:
    s = _Session(TOPOLOGY, chain)
    try:
        await s.send("boss", "leaves")
        assert [_senders(s.inbox(w)) for w in ("worker-1", "worker-2", "worker-3")] == [[("boss", "publish")]] * 3
        assert s.inbox("boss") == []
        await s.send("worker-1", "leaves")  # a leaf is linked to the hub only: nobody it can reach is a member
        assert len(s.inbox("worker-2")) == 1
    finally:
        s.close()


async def test_a_task_send_and_a_publish_to_the_same_group_reach_the_same_members(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        sendable = GroupSend.members(s.specs["a"], "team")
        assert sendable == ["b", "c"]
        await s.send("a", "team")
        assert [agent for agent in s.ids if s.inbox(agent)] == sendable
    finally:
        s.close()


async def test_a_group_task_tells_the_sender_what_each_member_did(chain: bool) -> None:
    from mas.library.standard.plugins.receive_api.base import ReceiveBase
    from mas.runtime.contracts.receive_api import Decision

    class Closed(ReceiveBase):
        plugin_id = "closed"

        def decide(self, env: Any, view: Any, agent: Any) -> Decision:
            return Decision("decline", reason="desk is closed")

    s = _Session(AUTHORED, chain)
    try:
        s.handles.host_of("c").set_plugin("c", Closed())
        out = await s.send("a", "team", "work", intent="task")
        assert out.splitlines() == ["[b] work", "[c] [send] declined: desk is closed"]
    finally:
        s.close()
