# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Two agents over real A2A: a send names a service, the link maps it to a media type, the peer routes it."""

from __future__ import annotations

import socket
import time
from types import SimpleNamespace
from typing import Any

import pytest
from library_ioa.plugins.a2a.agent_comm import A2AAgentComm
from library_ioa.plugins.a2a.exposure import A2AExposure
from library_ioa.plugins.webserver import UvicornWebServer
from mas.library.standard.plugins.send_api.builtin import Send
from mas.library.standard.plugins.system_tools.send import SendTool
from mas.runtime.contracts.send_api import Call
from mas.runtime.registry.agent_comm_routes import AgentCommRoute

CONCORD = "application/vnd.ioc-project.concord+xml"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait(port: int) -> None:
    deadline = time.monotonic() + 5
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


@pytest.fixture
def agent_b() -> Any:
    """Agent B: a model turn for plain messages, a protocol handler for the CONCORD media type."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    turns: list[str] = []
    protocol: list[list[str]] = []

    def agent(prompt: str, **_: Any) -> dict[str, str]:
        turns.append(prompt)
        return {"text": f"llm:{prompt}"}

    def concord(texts: list[str], session_id: str, caller: str) -> str:
        protocol.append(texts)
        return f"<ack of='{texts[0]}'/>"

    exposure = A2AExposure(
        endpoint={"protocol": "a2a", "usage": "listen", "url": url},
        webserver=UvicornWebServer(),
        protocols={CONCORD: concord},
    )
    handle = exposure.serve_background({"metadata": {"name": "b"}, "spec": {"description": "b"}}, agent)
    try:
        _wait(port)
        yield url, turns, protocol
    finally:
        handle.close()


def _sender(comm: A2AAgentComm) -> tuple[SendTool, Any]:
    tool = SendTool(comm=comm, allowed_peers=["b"])
    ctx = SimpleNamespace(
        agent_id="a",
        manifest=None,
        agent_comm=comm,
        agent_comm_routes={"b": AgentCommRoute("b", "a2a", comm)},
        delegation_peer_descriptions=None,
        send_peer_descriptions=None,
    )
    return tool, ctx


async def test_a_send_with_a_service_reaches_the_service_and_not_the_model(agent_b: Any) -> None:
    # kills: the service lost on the way down; protocol text reaching the model of the peer
    url, turns, protocol = agent_b
    comm = A2AAgentComm(url=url, timeout=10, services={"concord": CONCORD})
    try:
        tool, ctx = _sender(comm)
        reply = await tool.asend("b", "<init/>", service="concord", ctx=ctx)
    finally:
        comm.stop()
    assert reply == "<ack of='<init/>'/>"
    assert protocol == [["<init/>"]]
    assert turns == []


async def test_a_send_without_a_service_is_the_agent_as_before(agent_b: Any) -> None:
    # kills: the default path changed
    url, turns, protocol = agent_b
    comm = A2AAgentComm(url=url, timeout=10, services={"concord": CONCORD})
    try:
        tool, ctx = _sender(comm)
        reply = await tool.asend("b", "hello", ctx=ctx)
    finally:
        comm.stop()
    assert reply == "llm:hello"
    assert turns == ["hello"] and protocol == []


async def test_a_link_that_cannot_carry_the_service_refuses_it_before_sending(agent_b: Any) -> None:
    # kills: a service message going out as an ordinary task on a link that does not know it
    url, turns, protocol = agent_b
    comm = A2AAgentComm(url=url, timeout=10)
    try:
        tool, ctx = _sender(comm)
        reply = await tool.asend("b", "<init/>", service="concord", ctx=ctx)
    finally:
        comm.stop()
    assert reply == "[send] service 'concord' is not supported on this link"
    assert turns == [] and protocol == []


def test_the_send_api_reads_an_optional_service_argument() -> None:
    # kills: a service argument dropped by resolve; a default that is not empty
    api = Send.__new__(Send)
    api.intents = ["task"]
    api.mode = ""
    api.selects = lambda target: True  # type: ignore[method-assign]
    with_service = api.resolve("send", {"to": "b", "message": "m", "service": "concord"})
    without = api.resolve("send", {"to": "b", "message": "m"})
    assert isinstance(with_service, Call) and with_service.service == "concord"
    assert isinstance(without, Call) and without.service == ""
