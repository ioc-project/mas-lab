#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MCP read and write streams over a duplex message stream.

A duplex stream has ``asend(bytes)``, ``areceive(timeout)`` (a frame with a ``payload``) and ``aclose()``: the
SLIM substrate's ``SlimStream`` is one. Each MCP message is one JSON-RPC message in one stream message, the framing
of the ``slim-mcp`` package, so a client here reaches a server that package runs.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import mcp.types as types
from mcp.shared.message import SessionMessage

logger = logging.getLogger(__name__)

# How long one wait for the peer lasts before the reader asks again: a session is idle between calls.
POLL_S = 5.0

OpenStream = Callable[[], Awaitable[Any]]


def _is_idle(exc: Exception) -> bool:
    return getattr(exc, "kind", "") == "idle_timeout"


def _is_closed(exc: Exception) -> bool:
    return getattr(exc, "kind", "") == "session_closed"


@asynccontextmanager
async def jsonrpc_streams(open_stream: OpenStream, *, poll_s: float = POLL_S) -> AsyncIterator[tuple[Any, Any]]:
    """Open a duplex stream and yield MCP ``(read, write)`` streams over it; the stream closes on exit."""
    stream = await open_stream()
    read_writer, read = anyio.create_memory_object_stream[SessionMessage | Exception](0)
    write, write_reader = anyio.create_memory_object_stream[SessionMessage](0)

    async def reader() -> None:
        async with read_writer:
            while True:
                try:
                    frame = await stream.areceive(poll_s)
                    message = types.jsonrpc_message_adapter.validate_json(frame.payload, by_name=False)
                except Exception as exc:
                    if _is_idle(exc):
                        continue
                    if not _is_closed(exc):
                        logger.warning("MCP stream read failed (%s)", type(exc).__name__)
                        await read_writer.send(exc)
                    return
                await read_writer.send(SessionMessage(message))

    async def writer() -> None:
        async with write_reader:
            async for item in write_reader:
                data = item.message.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8")
                await stream.asend(data)

    try:
        async with anyio.create_task_group() as group:
            group.start_soon(reader)
            group.start_soon(writer)
            try:
                yield read, write
            finally:
                group.cancel_scope.cancel()
    finally:
        with anyio.CancelScope(shield=True):
            await stream.aclose()
