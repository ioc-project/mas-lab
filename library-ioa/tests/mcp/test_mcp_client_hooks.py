#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The MCP client is as it was when no session hook is given; a hook takes part in setup and nothing else changes."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from library_ioa.plugins.mcp.client import MCPClient
from mas.library.standard.lib.stack.session import SessionHook


class _Initialized:
    def model_dump(self, **_: object) -> dict:
        return {"protocolVersion": "2025-11-25", "capabilities": {}}


class _Session:
    def __init__(self) -> None:
        self.initialize = AsyncMock(return_value=_Initialized())
        self.release_initialized = AsyncMock()
        self.list_tools = AsyncMock(return_value=type("R", (), {"tools": [], "next_cursor": None, "ttl_ms": None})())
        self.call_tool = AsyncMock(return_value=type("D", (), {"model_dump": lambda self, **_: {"content": []}})())

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Transport:
    async def __aenter__(self) -> tuple[object, object]:
        return object(), object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


def test_with_no_hook_the_session_and_the_requests_are_the_sdk_defaults() -> None:
    """Kills: a default client that wraps requests in ``_meta`` or opens an advertising session for nobody."""
    client = MCPClient(url="http://127.0.0.1:9001/mcp")
    session = _Session()
    with (
        patch("library_ioa.plugins.mcp.client.streamable_http_client", return_value=_Transport()),
        patch("library_ioa.plugins.mcp.client.ClientSession", return_value=session) as plain,
        patch("library_ioa.plugins.mcp.client.AdvertisingSession") as advertising,
    ):
        asyncio.run(client.list_tools())
        asyncio.run(client.call_tool("t", {"a": 1}))
    assert plain.call_count == 2 and advertising.call_count == 0
    assert session.list_tools.call_args.kwargs["params"] is None
    assert "meta" not in session.call_tool.call_args.kwargs
    assert session.initialize.await_count == 2


def test_a_hook_advertises_before_initialize_and_settles_the_session_meta() -> None:
    order: list[str] = []

    class Hook(SessionHook):
        async def begin(self, sections, task):
            order.append(f"begin:{task}")
            return {"mcp.capabilities.experimental": {"x/y": {"v": 1}}}

        async def established(self, session):
            order.append("established")
            return {"x/proof": "p"}

    client = MCPClient(url="http://127.0.0.1:9001/mcp", session_hooks=[Hook()])
    session = _Session()
    session.initialize = AsyncMock(side_effect=lambda: order.append("initialize") or _Initialized())
    session.release_initialized = AsyncMock(side_effect=lambda: order.append("initialized sent"))
    with (
        patch("library_ioa.plugins.mcp.client.streamable_http_client", return_value=_Transport()),
        patch("library_ioa.plugins.mcp.client.AdvertisingSession", return_value=session) as advertising,
    ):
        asyncio.run(client.call_tool("t", {}))
    assert order == ["begin:initialize", "initialize", "established", "initialized sent"]
    assert advertising.call_args.kwargs["experimental"] == {"x/y": {"v": 1}}
    assert session.call_tool.call_args.kwargs["meta"] == {"x/proof": "p"}


def test_an_error_a_hook_raises_is_what_the_caller_gets_not_a_task_group_wrapper() -> None:
    class Refusing(SessionHook):
        async def established(self, session):
            raise PermissionError("identity: refused")

    client = MCPClient(url="http://127.0.0.1:9001/mcp", session_hooks=[Refusing()])

    class _Group(_Session):
        async def __aexit__(self, *exc: object) -> bool:
            if exc[0] is not None:
                raise BaseExceptionGroup("unhandled errors in a TaskGroup", [exc[1]])
            return False

    with (
        patch("library_ioa.plugins.mcp.client.streamable_http_client", return_value=_Transport()),
        patch("library_ioa.plugins.mcp.client.AdvertisingSession", return_value=_Group()),
    ):
        try:
            asyncio.run(client.list_tools())
        except BaseException as exc:  # noqa: BLE001
            raised = exc
    assert isinstance(raised, PermissionError) and str(raised) == "identity: refused"


def test_a_refused_session_never_sends_initialized() -> None:
    """Kills: the SDK's ``initialized`` notification (and its event stream) reaching the server before a hook
    has refused the session, which made what was on the wire after a refusal depend on timing."""

    class Refusing(SessionHook):
        async def established(self, session):
            raise RuntimeError("refused")

    client = MCPClient(url="http://127.0.0.1:9001/mcp", session_hooks=[Refusing()])
    session = _Session()
    with (
        patch("library_ioa.plugins.mcp.client.streamable_http_client", return_value=_Transport()),
        patch("library_ioa.plugins.mcp.client.AdvertisingSession", return_value=session),
    ):
        try:
            asyncio.run(client.call_tool("t", {}))
        except Exception:  # noqa: BLE001 - the refusal reaches the caller; what matters is what was sent
            pass
    session.release_initialized.assert_not_awaited()


def test_the_initialized_notification_is_held_until_released() -> None:
    import anyio
    from library_ioa.plugins.mcp.client import AdvertisingSession
    from mcp import types

    async def run() -> tuple[int, int]:
        to_server_w, to_server_r = anyio.create_memory_object_stream(8)
        _from_server_w, from_server_r = anyio.create_memory_object_stream(8)
        async with AdvertisingSession(from_server_r, to_server_w) as session:
            session.hold_initialized = True
            await session.send_notification(types.InitializedNotification())
            held = to_server_r.statistics().current_buffer_used
            await session.release_initialized()
            return held, to_server_r.statistics().current_buffer_used

    held, released = asyncio.run(run())
    assert (held, released) == (0, 1)


def test_a_disconnect_waits_for_a_session_a_hook_closed() -> None:
    """Kills: the loop stopping under the closing ``DELETE`` of a session a hook invalidated, which cancelled it."""
    from library_ioa.plugins.mcp.client import _Held

    async def run() -> list[str]:
        client = MCPClient(url="http://127.0.0.1:9001/mcp")
        held = _Held("scope", id(asyncio.get_running_loop()))
        held.stop = asyncio.Event()
        done: list[str] = []

        async def owner() -> None:
            await held.stop.wait()
            await asyncio.sleep(0.05)  # the closing request
            done.append("closed")

        held.owner = asyncio.get_running_loop().create_task(owner())
        client._held[held.scope] = held
        client._invalidate()
        await asyncio.sleep(0)
        await client._close_held()
        done.append("disconnected")
        return done

    assert asyncio.run(run()) == ["closed", "disconnected"]
