#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send tool carries a call only through the delegation APIs its send API and its link declared."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.send_api.builtin import Roster, Send
from mas.library.standard.plugins.system_tools.send import SendTool

PEERS = ["w1", "w2"]


async def _run(agent: str, task: str, *_: object) -> str:
    return f"ok:{agent}:{task}"


def _ctx() -> SimpleNamespace:
    manifest = {
        "metadata": {"name": "boss"},
        "spec": {"communication": {"peers": [{"id": m} for m in PEERS], "groups": {"team": PEERS}}},
    }
    return SimpleNamespace(
        agent_id="boss",
        manifest=manifest,
        agent_comm=None,
        agent_comm_routes=None,
        delegation_peer_descriptions=None,
        send_peer_descriptions=None,
    )


class _NoSendApi(Send):
    """A send API that declared nothing: it may carry no call."""

    USES = frozenset()


class _NoGroup(Send):
    USES = frozenset({"delegation.send", "delegation.send_wait"})


class _NoAnswer(Roster):
    USES = frozenset()


class _Link(LocalAgentComm):
    """A local link that declares only what its class lists."""

    USES = frozenset({"delegation.send", "delegation.send_wait"})


class _DeafLink(LocalAgentComm):
    USES = frozenset()


def _tool(api: Any, link: Any = None) -> SendTool:
    return SendTool(comm=link or LocalAgentComm(_run), allowed_peers=PEERS, apis=[api])


async def test_a_send_api_that_did_not_declare_sending_is_refused_with_the_name_of_the_api() -> None:
    out = await _tool(_NoSendApi({})).acall_delegate_tool("send", {"to": "w1", "message": "hi"}, ctx=_ctx())
    assert out.startswith("[send]") and "delegation.send" in out


async def test_a_fan_out_to_a_group_needs_the_delegation_api_it_is_made_through_to_declare_group() -> None:
    refusing, allowing = _tool(_NoGroup({})), _tool(Send({}))
    refused = await refusing.asend("team", "hi", ctx=_ctx(), via=refusing._send_door(refusing._send_api_for(None)[0]))
    assert refused.startswith("[send]") and "delegation.group" in refused
    allowed = await allowing.asend("team", "hi", ctx=_ctx(), via=allowing._send_door(allowing._send_api_for(None)[0]))
    assert allowed.splitlines() == ["[w1] ok:w1:hi", "[w2] ok:w2:hi"]


async def test_a_model_send_to_a_group_is_refused_end_to_end_when_the_send_api_did_not_declare_group() -> None:
    refused = await _tool(_NoGroup({})).acall_delegate_tool("send", {"to": "team", "message": "hi"}, ctx=_ctx())
    assert refused.startswith("[send]") and "delegation.group" in refused
    allowed = await _tool(Send({})).acall_delegate_tool("send", {"to": "team", "message": "hi"}, ctx=_ctx())
    assert allowed.splitlines() == ["[w1] ok:w1:hi", "[w2] ok:w2:hi"]


async def test_a_send_api_that_answers_without_declaring_it_is_refused() -> None:
    out = await _tool(_NoAnswer({})).acall_delegate_tool("list_addresses", {}, ctx=_ctx())
    assert out.startswith("[send]") and "delegation.answer" in out


async def test_a_link_that_did_not_declare_headers_refuses_a_message_that_carries_them() -> None:
    tool = SendTool(comm=_DeafLink(_run), allowed_peers=PEERS, apis=[])
    out = await tool.asend("w1", "hi", headers={"x-mark": "1"})
    assert out.startswith("[send]") and "delegation.headers" in out


async def test_a_link_that_did_not_declare_sending_is_refused() -> None:
    out = await SendTool(comm=_DeafLink(_run), allowed_peers=PEERS, apis=[]).asend("w1", "hi")
    assert out.startswith("[send]") and "delegation.send" in out


async def test_a_link_that_did_not_declare_the_sender_is_handed_none() -> None:
    tool = SendTool(comm=_Link(_run), allowed_peers=PEERS, apis=[])
    assert tool._link_door(tool._comm).sender("boss") == ""


async def test_adelegate_sends_a_task_through_the_same_doors() -> None:
    tool = SendTool(comm=LocalAgentComm(_run), allowed_peers=PEERS, apis=[])
    assert await tool.adelegate("w1", "go") == "ok:w1:go"
