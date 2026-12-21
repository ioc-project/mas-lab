#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The live engine's probes, its ports for the layer stacks, and the provider exchange (plain and streamed)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import (
    LiveLlmEngine,
    _InfraDispatchPort,
    _LlmExchangePort,
)
from mas.runtime.driver.executors.tool import ToolExecutionError


class Plain:
    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        return {"role": "assistant", "content": "plain", "finish_reason": "stop", "seen": sorted(kwargs)}


class Streaming(Plain):
    def __init__(self, chunks: list[Any]) -> None:
        self.chunks = chunks

    async def achat_completion_stream(self, **kwargs: Any):
        for chunk in self.chunks:
            yield chunk


def engine(provider: Any = None, **kw: Any) -> LiveLlmEngine:
    return LiveLlmEngine(
        manifest={"metadata": {"name": "a"}, "spec": {}}, llm_provider=provider, use_cache=False, model="stub", **kw
    )


async def test_peer_probe_is_none_without_a_delegation_probe():
    eng = engine(Plain())
    assert await eng.aprobe_peer("peer") is None

    class Link:
        async def aprobe(self, name, ctx=None):
            return name == "up"

    eng.delegation = Link()
    assert await eng.aprobe_peer("up") is True
    assert await eng.aprobe_peer("down") is False


async def test_tool_probe_needs_a_provider_and_an_idempotent_tool():
    with pytest.raises(ToolExecutionError, match="no tool provider"):
        await engine(Plain()).aprobe_tool("t", {})

    class Provider:
        def __init__(self) -> None:
            self.probed: list[tuple[str, dict]] = []

        async def aprobe_tool(self, name, arguments, ctx=None):
            self.probed.append((name, arguments))

    provider = Provider()
    eng = engine(Plain(), tool_provider=provider)
    with pytest.raises(ToolExecutionError, match="not declared idempotent"):
        await eng.aprobe_tool("writes", {"a": 1})
    assert provider.probed == []


async def test_infra_port_delegates_to_the_engine():
    eng = engine(Plain())
    port = _InfraDispatchPort(eng)
    assert port.model == "stub" and port.api_base == eng.api_base
    assert port.llm_proxy is eng.llm_proxy and port.llm_proxies is eng.llm_proxies and port.ctx is eng.ctx
    assert await port.aprobe_peer("p") is None
    with pytest.raises(ToolExecutionError):
        await port.aprobe_tool("t", {})


async def test_exchange_port_reads_the_model_of_the_call_in_flight():
    eng = engine(Plain())
    port = _LlmExchangePort(eng)
    assert port.model == "stub" and port.api_base == ""
    assert port.llm_proxy is eng.llm_proxy and port.llm_proxies is eng.llm_proxies and port.ctx is eng.ctx


async def test_plain_provider_answers_one_completion_without_the_stream_flag():
    result = await engine(Plain())._acomplete_once({"model": "m", "_result": {"x": 1}})
    assert result["content"] == "plain" and result["seen"] == ["model"]


async def test_streamed_completion_is_assembled_from_text_chunks_and_announces_deltas():
    deltas: list[str] = []
    provider = Streaming([{"delta": "he"}, {"content": "llo"}, "!"])
    eng = engine(provider)
    eng._emit_llm_delta = deltas.append  # observation point: what a client would see arrive
    result = await eng._acomplete_once({"model": "m"})
    assert result == {"role": "assistant", "content": "hello!", "finish_reason": "stop"}
    assert deltas == ["he", "llo", "!"]


async def test_streamed_completion_prefers_the_assembled_message():
    final = {"role": "assistant", "content": "full", "tool_calls": []}
    eng = engine(Streaming([{"delta": "fu"}, final]))
    eng._emit_llm_delta = lambda text: None
    assert await eng._acomplete_once({}) == final


async def test_exchange_body_needs_a_call_in_flight():
    with pytest.raises(RuntimeError, match="without an LLM call"):
        await engine(Plain())._aexchange(SimpleNamespace())  # type: ignore[arg-type]
