# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A held MCP session's users and retirement, and the one retry of a request, are tables the client applies."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from library_ioa.plugins.mcp import client as mod
from library_ioa.plugins.mcp.client import MCPClient, McpError, _Held
from mas.runtime.machines import spec


@pytest.mark.parametrize("table", [mod._HELD_TABLE, mod._RETRY_TABLE])
def test_the_tables_keep_their_claims(table):
    assert spec.check_properties(table) == []
    assert table.problems() == []


def test_a_retired_session_closes_when_its_last_user_is_done_and_not_before():
    held = _Held("s", 1)
    assert [held.step("use"), held.step("use")] == ["serve", "serve"]
    assert held.step("retire") == "drain" and held.retired and held.users == 2
    assert [held.step("release"), held.step("release")] == ["keep", "stop"]
    assert held.state == ("closed", 0) and held.step("retire") == "again"


def test_an_unused_session_closes_at_once_and_is_not_handed_out_again():
    held = _Held("s", 1)
    assert held.step("retire") == "stop"
    assert held.step("use") == "refuse" and held.users == 0


def _gone() -> McpError:
    try:
        return McpError(-32600, "Session not found")  # mcp 2.x
    except TypeError:  # pragma: no cover - mcp 1.x takes the error data
        from mcp.types import ErrorData

        return McpError(ErrorData(code=-32600, message="Session not found"))


def _client(hooks: bool = True) -> MCPClient:
    client = MCPClient(url="http://127.0.0.1:9001/mcp")
    client._sticky = True
    client.session_hooks = [SimpleNamespace(scope=lambda: "who")] if hooks else []  # type: ignore[list-item]
    return client


def _retried(client: MCPClient, failures: list[BaseException]):
    calls = []

    async def attempt():
        calls.append(1)
        if failures:
            raise failures.pop(0)
        return "ok"

    async def run():
        try:
            return await client._retrying(attempt)
        except Exception as exc:
            return exc

    return asyncio.run(run()), len(calls)


def test_a_forgotten_session_is_retried_once_and_only_with_a_hook():
    assert _retried(_client(), [_gone()]) == ("ok", 2)
    result, calls = _retried(_client(), [_gone(), _gone()])
    assert isinstance(result, McpError) and calls == 2
    result, calls = _retried(_client(hooks=False), [_gone()])
    assert isinstance(result, McpError) and calls == 1
    result, calls = _retried(_client(), [ValueError("tool failed")])
    assert isinstance(result, ValueError) and calls == 1
