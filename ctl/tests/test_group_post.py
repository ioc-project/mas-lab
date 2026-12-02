#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``post`` and a send to a group name use the same groups: the ones mas-ctl compiled into the agent's spec.

Each test compiles a real MAS document (authored ``agency.groups``, or a topology that publishes groups), opens the
session's links the way every entry point does, and calls the ``post`` tool of each agent. ``post`` delivers
through the session inbox whatever the link, so each test runs with the default link and with a Flavour chain (an
agent that sends over a chain holds a stack link).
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
from mas.library.standard.plugins.system_tools.inbox import InboxPlugin
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.registry import get_registry
from mas.runtime.secrets import prepare_manifest
from mas.runtime.system_plugins import SessionContext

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
            manifest: dict[str, Any] = {"metadata": {"name": agent}, "spec": {"activation": "inbox"}}
            compile_agent_spec(manifest, self.mas["spec"]["workflow"], agent_id=agent, mas=self.mas)
            self.specs[agent] = manifest["spec"]
        resolved = ResolvedInfra()
        if chain:
            rows = prepare_manifest(
                {"fabric": {"protocol": "local-group", "identity": "acme/lab/mas", "usage": ["connect", "listen"]}}
            )
            resolved = bind_flavour(
                ResolvedInfra(applications=rows), {"bind": {"agent_comm": ["fabric"]}}, agent_ids=self.ids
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
        self.host = self.handles.host
        for agent in self.ids:
            self.host.bind(agent, SESSION, lambda text: text)

    def post(self, agent: str, group: str, text: str = "hi") -> str:
        tools = InboxPlugin().make_instance(SessionContext(spec=self.specs[agent], agent_id=agent, session_id=SESSION))
        ctx = SimpleNamespace(agent_comm=self.comms.comm_for(agent), agent_id=agent, session_id=SESSION)
        return tools.call("post", {"group": group, "text": text}, ctx=ctx)

    def inbox(self, agent: str) -> list[Any]:
        return [i.envelope for i in self.host.mailbox.queue.pending(SESSION, agent_id=agent)]

    def close(self) -> None:
        self.handles.close()


@pytest.fixture(params=[False, True], ids=["default-link", "flavour-chain"])
def chain(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


def _senders(env: list[Any]) -> list[tuple[str, str]]:
    return [(e.sender.split("/")[-1], e.intent) for e in env]


def test_a_member_posts_to_its_group_and_the_other_members_get_one_item_each(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        s.post("a", "team")
        assert _senders(s.inbox("b")) == [("a", "publish")]
        assert _senders(s.inbox("c")) == [("a", "publish")]
        assert s.inbox("a") == [] and s.inbox("d") == []
    finally:
        s.close()


def test_an_agent_outside_the_group_cannot_post_to_it(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        with pytest.raises(AgentCommError, match="not declared"):
            s.post("d", "team")
        assert all(s.inbox(a) == [] for a in s.ids)
    finally:
        s.close()


def test_an_undeclared_group_is_refused(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        with pytest.raises(AgentCommError, match="not declared"):
            s.post("a", "nobody")
    finally:
        s.close()


def test_a_group_the_topology_publishes_works_like_an_authored_one(chain: bool) -> None:
    s = _Session(TOPOLOGY, chain)
    try:
        s.post("worker-1", "leaves")
        assert _senders(s.inbox("worker-2")) == [("worker-1", "publish")]
        assert _senders(s.inbox("worker-3")) == [("worker-1", "publish")]
        assert s.inbox("boss") == []
        with pytest.raises(AgentCommError, match="not declared"):
            s.post("boss", "leaves")  # the hub reaches the group but is no member of it
    finally:
        s.close()


def test_a_send_and_a_post_to_the_same_group_reach_the_same_members(chain: bool) -> None:
    s = _Session(AUTHORED, chain)
    try:
        sendable = GroupSend.members(s.specs["a"], "team")
        assert sendable == ["b", "c"]
        s.post("a", "team")
        assert [agent for agent in s.ids if s.inbox(agent)] == sendable
    finally:
        s.close()
