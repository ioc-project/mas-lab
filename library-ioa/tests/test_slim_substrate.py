#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The SLIM substrate: duplex streams between named peers, and MCP carried over them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import slim_node_fake as slim_fake
from library_ioa.plugins.mcp.client import MCPClient
from library_ioa.plugins.mcp.layer import McpLayer
from library_ioa.plugins.mcp.provider import MCPToolProvider
from library_ioa.plugins.mcp.spec import MCPProviderSpec
from library_ioa.plugins.mcp.streams import jsonrpc_streams
from library_ioa.plugins.slim.actor import _SHARED_LOOP, ConnectionActor, SlimBindingError
from library_ioa.plugins.slim.agent_comm import SlimAgentComm
from library_ioa.plugins.slim.call import SlimCallTransport, local_name, peer_of
from library_ioa.plugins.slim.service import SlimService
from library_ioa.plugins.slim.substrate import FrameTooLarge, SlimPeer
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.runtime.layers.compose import declared_protocol_layers
from mcp.server.mcpserver import MCPServer

_SECRET = "e4aaecb9ae0b23b82086bb8a8633e01fba16ae8d9c1379a613c00838"
_NODE = "http://127.0.0.1:46357"


@pytest.fixture(autouse=True)
def _fake_node(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("library_ioa.plugins.slim.actor.load_slim_bindings", lambda: slim_fake)
    monkeypatch.setattr(ConnectionActor, "SUBSCRIBE_SETTLE_S", 0.0)
    monkeypatch.setattr(ConnectionActor, "ROUTE_SETTLE_S", 0.0)
    slim_fake.FakeWorld.reset()
    yield
    assert _SHARED_LOOP._refs == 0, "a test left a SLIM actor running"


def _service(identity: str = "acme/lab/mas", **kwargs: object) -> SlimService:
    return SlimService(identity=identity, url=_NODE, secret=_SECRET, timeout_s=0.25, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def pair():
    """Two started peers on one service: ``client`` and ``server``."""
    service = _service()
    client = SlimPeer(service, name="acme/lab/mas/client")
    server = SlimPeer(service, name="acme/lab/mas/server")
    client.start()
    server.actor.submit(server.astart())
    yield client, server
    client.stop()
    server.stop()
    service.close()


async def _echo_once(server: SlimPeer) -> bytes:
    stream = await server.aaccept(2.0)
    frame = await stream.areceive(2.0)
    await stream.asend(b"echo:" + frame.payload)
    return frame.payload


async def test_a_stream_carries_a_message_each_way_and_names_the_sender(pair) -> None:
    client, server = pair
    stream = await client.aopen("acme/lab/mas.server", label="server")
    served = asyncio.create_task(_echo_once(server))
    await stream.asend(b"ping")
    reply = await stream.areceive(2.0)
    assert reply.payload == b"echo:ping"
    assert await served == b"ping"
    await stream.aclose()
    await stream.aclose()  # a second close does nothing
    with pytest.raises(AgentCommError, match="closed"):
        await stream.asend(b"late")


async def test_a_message_over_the_limit_is_refused_both_ways() -> None:
    service = _service()
    client = SlimPeer(service, name="acme/lab/mas/client", max_message_size=8)
    server = SlimPeer(service, name="acme/lab/mas/server", max_message_size=8)
    try:
        client.start()
        await server.run(server.astart(), timeout=2)
        stream = await client.aopen("acme/lab/mas.server")
        with pytest.raises(AgentCommError, match="byte limit"):
            await stream.asend(b"x" * 9)
        # the receiving peer bounds what it reads, whatever the sender allowed
        client.max_message_size = 100
        accepted = await server.aaccept(1.0)
        await stream.asend(b"y" * 50)
        with pytest.raises(FrameTooLarge):
            await accepted.areceive(1.0)
    finally:
        client.stop()
        server.stop()
        service.close()


async def test_a_receive_that_finds_nothing_is_an_idle_timeout(pair) -> None:
    client, _server = pair
    stream = await client.aopen("acme/lab/mas.server")
    with pytest.raises(SlimBindingError) as caught:
        await stream.areceive(0.05)
    assert caught.value.kind == "idle_timeout"


def test_a_peer_that_is_not_started_refuses_to_open() -> None:
    peer = SlimPeer(_service(), name="acme/lab/mas/client")
    with pytest.raises(AgentCommError, match="not started"):
        asyncio.run(peer.aopen("acme/lab/mas.server"))


def test_a_peer_name_is_three_parts() -> None:
    service = _service()
    peer = SlimPeer(service, name="acme/lab/mas/client")
    try:
        peer.start()
        with pytest.raises(AgentCommError, match="three-part"):
            peer.name_of("acme/lab")
    finally:
        peer.stop()
        service.close()


# --- MCP over a duplex stream -------------------------------------------------------------------------------------


class _Pipe:
    """One end of an in-memory duplex stream with the substrate's stream methods."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.peer: _Pipe | None = None
        self.closed = False

    async def asend(self, data: bytes) -> None:
        assert self.peer is not None
        await self.peer.inbox.put(data)

    async def areceive(self, timeout: float) -> SimpleNamespace:
        try:
            payload = await asyncio.wait_for(self.inbox.get(), timeout)
        except TimeoutError:
            raise SlimBindingError("idle_timeout") from None
        if payload is None:
            raise SlimBindingError("session_closed")
        return SimpleNamespace(payload=payload, source="")

    async def aclose(self) -> None:
        if not self.closed:
            self.closed = True
            assert self.peer is not None
            await self.peer.inbox.put(None)


def _pipes() -> tuple[_Pipe, _Pipe]:
    a, b = _Pipe(), _Pipe()
    a.peer, b.peer = b, a
    return a, b


async def test_a_real_mcp_server_and_client_talk_over_the_stream() -> None:
    server = MCPServer("over-slim")

    @server.tool()
    def add(a: int, b: int) -> str:
        return str(a + b)

    low = server._lowlevel_server
    served: list[asyncio.Task] = []
    opened_ends: list[_Pipe] = []

    async def serve(theirs: _Pipe) -> None:
        async def opened() -> _Pipe:
            return theirs

        async with jsonrpc_streams(opened) as (read, write):
            await low.run(read, write, low.create_initialization_options())

    async def client_stream() -> _Pipe:
        # every MCP session is its own SLIM session: a new stream, answered by a new server run
        ours, theirs = _pipes()
        opened_ends.append(ours)
        served.append(asyncio.create_task(serve(theirs)))
        return ours

    client = MCPClient(open_stream=client_stream)
    try:
        tools = await asyncio.wait_for(client.list_tools(), 10)
        assert [t["name"] for t in tools] == ["add"]
        result = await asyncio.wait_for(client.call_tool("add", {"a": 2, "b": 3}), 10)
        assert result["content"][0]["text"] == "5"
    finally:
        await client.disconnect()
        for task in served:
            task.cancel()
        await asyncio.gather(*served, return_exceptions=True)
    assert opened_ends and all(end.closed for end in opened_ends)


async def test_a_stream_that_closes_ends_the_mcp_read_side() -> None:
    ours, theirs = _pipes()

    async def opened() -> _Pipe:
        return ours

    async with jsonrpc_streams(opened) as (read, _write):
        await theirs.aclose()
        with pytest.raises(Exception):  # noqa: B017, PT011 - anyio's end-of-stream
            await asyncio.wait_for(read.receive(), 2)


async def test_an_idle_stream_keeps_the_mcp_read_side_open() -> None:
    ours, theirs = _pipes()

    async def opened() -> _Pipe:
        return ours

    async with jsonrpc_streams(opened, poll_s=0.01) as (read, _write):
        await asyncio.sleep(0.1)  # several idle polls
        await theirs.asend(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
        item = await asyncio.wait_for(read.receive(), 2)
        assert item.message.method == "notifications/initialized"


# --- url forms and the provider ---------------------------------------------------------------------------------


_ROW = {
    "id": "calc",
    "protocol": "mcp",
    "url": "slim://acme/lab/calc",
    "slim": {"url": _NODE, "identity": "acme/lab/agent", "secret": {"secret": "slim"}},
}


def test_a_slim_url_is_sugar_for_slim_then_mcp() -> None:
    steps = declared_protocol_layers("tool_provider", "mcp", _ROW)
    assert [s["layer"] for s in steps] == ["slim", "mcp"]
    below = steps[0]["params"]
    assert below["peer"] == "slim://acme/lab/calc" and below["url"] == _NODE and below["row_id"] == "calc"
    assert "slim" not in steps[1]["params"]


def test_an_http_url_stays_http_then_mcp() -> None:
    steps = declared_protocol_layers(
        "tool_provider", "mcp", {"id": "x", "protocol": "mcp", "url": "http://127.0.0.1:9/mcp"}
    )
    assert [s["layer"] for s in steps] == ["http", "mcp"]


def test_the_spec_reads_a_slim_url_as_the_slim_transport() -> None:
    binding = MCPProviderSpec.from_dict({**_ROW, "name": "calc"})
    assert binding.transport == "slim" and binding.slim["identity"] == "acme/lab/agent"


@pytest.mark.parametrize("url", ["http://acme/lab/calc", "slim://acme/lab", "slim://acme//calc", "slim://a/b/c/d", ""])
def test_a_url_that_is_not_a_slim_server_name_is_refused(url: str) -> None:
    with pytest.raises(AgentCommError):
        peer_of(url)


def test_the_client_app_name_is_the_identity_plus_the_row_id() -> None:
    assert local_name("acme/lab/agent", "calc.v1") == "acme/lab/agent/calc-v1"


def test_a_slim_row_without_a_slim_block_is_refused() -> None:
    row = {k: v for k, v in _ROW.items() if k != "slim"}
    with pytest.raises(ValueError, match="slim"):
        MCPToolProvider.from_provider_spec({**row, "name": "calc", "kind": "mcp"})


def test_a_slim_row_builds_an_mcp_client_over_the_slim_transport() -> None:
    row = {**_ROW, "slim": {**_ROW["slim"], "secret": _SECRET}, "name": "calc", "kind": "mcp"}
    provider = MCPToolProvider.from_provider_spec(row)
    try:
        layer = provider.inner
        assert isinstance(layer, McpLayer)
        assert isinstance(layer.inner, SlimCallTransport)
        assert layer.wrapper._client.open_stream == layer.inner.open_stream
        assert layer.inner.peer == "acme/lab/calc"
    finally:
        provider.close()


def test_a_slim_row_with_a_short_secret_is_refused_when_built() -> None:
    row = {**_ROW, "slim": {**_ROW["slim"], "secret": "short"}, "name": "calc", "kind": "mcp"}
    with pytest.raises(AgentCommError, match="too short"):
        MCPToolProvider.from_provider_spec(row)


async def test_a_slim_transport_opens_a_stream_to_its_server() -> None:
    service = _service("acme/lab/agent")
    server = SlimPeer(service, name="acme/lab/calc")
    transport = SlimCallTransport(service, peer="acme/lab/calc", name="acme/lab/agent/calc-client")
    try:
        service.start()
        await server.run(server.astart(), timeout=2)
        stream = await transport.open_stream()
        accepted = await server.aaccept(1.0)
        await stream.asend(b"hello")
        assert (await accepted.areceive(1.0)).payload == b"hello"
        await stream.aclose()
    finally:
        transport.stop()
        server.stop()
        service.close()
    with pytest.raises(AgentCommError, match="stopped"):
        await transport.open_stream()


def test_the_slim_layer_wraps_only_for_tool_calls() -> None:
    with pytest.raises(AgentCommError, match="tool calls"):
        SlimAgentComm.wrap(None, {}, call_kinds=("send",))
