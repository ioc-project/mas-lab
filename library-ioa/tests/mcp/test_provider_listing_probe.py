#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An MCP tool provider lists its tools and probes its server; with ``typed_errors`` its failures are typed."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from library_ioa.plugins.mcp.provider import MCPToolProvider
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import can_list, can_probe

REQ = httpx.Request("POST", "http://mcp.invalid/mcp")


class Client:
    """A client wrapper whose server is up, or fails the way a transport does."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.fail, self.listed, self.dropped = fail, 0, 0

    async def list_tools(self, **_: Any) -> list[dict[str, Any]]:
        self.listed += 1
        if self.fail:
            raise self.fail
        return [{"name": "b", "inputSchema": {}}, {"name": "a", "inputSchema": {}}, {"name": "b"}]

    async def call_tool(self, name: str, arguments: dict[str, Any], **_: Any) -> Any:
        if self.fail:
            raise self.fail
        return {"content": [{"type": "text", "text": "ok"}]}

    def invalidate_list_cache(self) -> None:
        self.dropped += 1


def provider(fail: BaseException | None = None, claim: Any = "*", **kw: Any) -> MCPToolProvider:
    return MCPToolProvider(Client(fail), provider_name="srv", tools_claim=claim, **kw)


def test_it_lists_the_tools_of_its_server() -> None:
    p = provider()
    assert can_list(p) and can_probe(p)
    assert asyncio.run(p.listing()) == ("b", "a")


def test_a_claim_that_names_its_tools_is_its_listing_and_asks_nobody() -> None:
    p = provider(claim=["x", "y"])
    assert asyncio.run(p.listing()) == ("x", "y") and p._client.listed == 0


def test_a_listing_failure_is_typed_and_unsent_when_the_server_was_never_reached() -> None:
    down = ExceptionGroup("tg", [httpx.ConnectError("refused", request=REQ)])
    with pytest.raises(ClassifiedFailure) as raised:
        asyncio.run(provider(down).listing())
    assert raised.value.sent is False


def test_probe_asks_afresh_and_never_raises() -> None:
    p = provider()
    assert asyncio.run(p.probe()).ok is True
    assert p._client.dropped == 1 and p._client.listed == 1
    down = asyncio.run(provider(httpx.ConnectError("refused", request=REQ)).probe())
    assert down.ok is False and down.error


def test_by_default_a_failed_call_is_an_error_answer() -> None:
    answer = asyncio.run(provider(httpx.ConnectError("refused", request=REQ)).acall_tool("a", {}))
    assert answer["is_error"] is True


def test_with_typed_errors_a_failed_call_is_raised_with_sent() -> None:
    for fail, sent, klass in (
        (ExceptionGroup("tg", [httpx.ConnectError("refused", request=REQ)]), False, FailureClass.TRANSIENT),
        (httpx.ReadTimeout("no answer", request=REQ), True, FailureClass.TRANSIENT),
    ):
        p = provider(fail, typed_errors=True)
        with pytest.raises(ClassifiedFailure) as raised:
            asyncio.run(p.acall_tool("a", {}))
        assert raised.value.sent is sent and raised.value.failure_class is klass


def test_a_route_stage_asks_for_typed_failures_of_a_provider_that_has_them_off() -> None:
    from mas.runtime.reliability.provider_caps import requesting_typed

    p = provider(ExceptionGroup("tg", [httpx.ConnectError("refused", request=REQ)]))
    with requesting_typed(), pytest.raises(ClassifiedFailure) as raised:
        asyncio.run(p.acall_tool("a", {}))
    assert raised.value.sent is False
    assert asyncio.run(p.acall_tool("a", {}))["is_error"] is True  # outside the block it answers as before
