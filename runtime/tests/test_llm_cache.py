#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for shared LLM cache helpers and cache modes."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.infra.llm_cache import LlmCacheMiddleware
from mas.library.standard.plugins.llm.cache import CacheLLMProvider
from mas.runtime.engine.llm_cache import (
    assistant_message_from_cache_content,
    bind_route_cache_key,
    install_cli_path,
    legacy_preview_cache_key,
    llm_cache_key,
    lookup_preview_cache,
    resolve_cache_path,
)
from mas.runtime.engine.llm_live import LiveLlmEngine
from mas.runtime.schema.egress import InvokeEngineIo


def _llm_cache_layer(provider):
    cur = getattr(provider, "_stack", provider)
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, LlmCacheMiddleware):
            return cur
        cur = getattr(cur, "inner", None)
    raise AssertionError(f"no llm_cache layer on {type(provider).__name__}")


@pytest.fixture(autouse=True)
def _clean_cache_paths():
    from mas.runtime.engine import llm_cache

    before = llm_cache.snapshot_paths()
    yield
    llm_cache._PATHS.update(before)


def test_resolve_cache_path_prefers_explicit_argument(tmp_path, monkeypatch):
    install_cli_path(tmp_path / "cli-cache.json")
    explicit = tmp_path / "explicit-cache.json"
    assert resolve_cache_path(explicit) == explicit.resolve()


def test_resolve_cache_path_uses_cli_path_then_host_default(tmp_path, monkeypatch):
    from mas.runtime.engine.llm_cache import bind_paths

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    host = tmp_path / "host.json"
    cli = tmp_path / "cli.json"
    with bind_paths(default=str(host)):
        assert resolve_cache_path() == host.resolve()
        install_cli_path(cli)
        assert resolve_cache_path() == cli.resolve()
    install_cli_path(None)
    assert resolve_cache_path() == tmp_path / "xdg" / "mas" / "llm_cache.json"


def test_resolve_cache_path_ignores_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("MAS_LLM_CACHE", str(tmp_path / "env-cache.json"))
    assert resolve_cache_path() == tmp_path / "mas" / "llm_cache.json"


def test_resolve_cache_path_defaults_under_shared_xdg_cache_root(tmp_path, monkeypatch):
    """Same $XDG_CACHE_HOME/mas root as the trace/artifacts caches (mas.runtime.xdg)."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert resolve_cache_path() == tmp_path / "mas" / "llm_cache.json"


def test_llm_cache_key_includes_tools():
    messages = [{"role": "user", "content": "hi"}]
    without_tools = llm_cache_key("mock", messages, None)
    with_tools = llm_cache_key(
        "mock",
        messages,
        [{"type": "function", "function": {"name": "tool-a"}}],
    )
    assert without_tools != with_tools


def test_llm_cache_key_includes_sampling_and_reasoning():
    messages = [{"role": "user", "content": "hi"}]
    base = llm_cache_key("gpt-5", messages, None, params={"temperature": 0.2, "max_tokens": 10})
    hotter = llm_cache_key("gpt-5", messages, None, params={"temperature": 0.9, "max_tokens": 10})
    thinking = llm_cache_key(
        "gpt-5",
        messages,
        None,
        params={"temperature": 0.2, "max_tokens": 10, "reasoning": {"effort": "high"}},
    )
    assert base != hotter
    assert base != thinking


def test_assistant_message_from_cache_content_parses_tool_calls():
    raw = '{"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}]}'
    msg = assistant_message_from_cache_content(raw)
    assert msg is not None
    assert msg["content"] is None
    assert msg["tool_calls"][0]["function"]["name"] == "t"


class _StubProvider:
    kind = "openai"

    def __init__(self, message: dict) -> None:
        self.message = message
        self.calls = 0

    async def achat_completion(self, **kwargs):
        self.calls += 1
        return dict(self.message)


async def test_cache_provider_misses_when_reasoning_changes(tmp_path) -> None:
    inner = _StubProvider({"role": "assistant", "content": "a"})
    provider = CacheLLMProvider(inner, cache_path=tmp_path / "c.json", allow_read=True, allow_write=True)
    messages = [{"role": "user", "content": "hi"}]
    await provider.achat_completion(model="gpt-5", messages=messages, api_key="k", reasoning={"effort": "low"})
    inner.message = {"role": "assistant", "content": "b"}
    out = await provider.achat_completion(model="gpt-5", messages=messages, api_key="k", reasoning={"effort": "high"})
    assert out["content"] == "b"
    assert inner.calls == 2
    replay = await provider.achat_completion(model="gpt-5", messages=messages, api_key="k", reasoning={"effort": "low"})
    assert replay["content"] == "a"
    assert replay["_mas_cache_status"] == "hit"
    assert inner.calls == 2


async def test_live_llm_wraps_cache_provider_when_cache_path_set(tmp_path) -> None:
    cache_path = tmp_path / "llm-cache.json"
    inner = _StubProvider({"role": "assistant", "content": "fresh-response"})
    engine = LiveLlmEngine(
        llm_provider=inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=False,
        cache_write=True,
    )
    assert _llm_cache_layer(engine.llm_provider) is not None
    out = await engine._achat_completion([{"role": "user", "content": "hi"}], api_key="", tools=None)
    assert out["content"] == "fresh-response"
    assert cache_path.is_file()
    assert inner.calls == 1

    inner2 = _StubProvider({"role": "assistant", "content": "should-not-hit"})
    second = LiveLlmEngine(
        llm_provider=inner2,
        cache_path=cache_path,
        use_cache=True,
        cache_read=False,
        cache_write=True,
    )
    await second._achat_completion([{"role": "user", "content": "hi"}], api_key="", tools=None)
    assert inner2.calls == 1


async def test_live_llm_cache_read_hit_skips_inner(tmp_path) -> None:
    cache_path = tmp_path / "llm-cache.json"
    writer_inner = _StubProvider({"role": "assistant", "content": "cached-response"})
    writer = LiveLlmEngine(
        llm_provider=writer_inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=False,
        cache_write=True,
    )
    await writer._achat_completion([{"role": "user", "content": "hello"}], api_key="", tools=None)

    reader_inner = _StubProvider({"role": "assistant", "content": "live"})
    reader = LiveLlmEngine(
        llm_provider=reader_inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=True,
        cache_write=False,
    )
    out = await reader._achat_completion([{"role": "user", "content": "hello"}], api_key="", tools=None)
    assert out["content"] == "cached-response"
    assert reader_inner.calls == 0


async def test_live_engine_reports_provider_cache_hit(tmp_path) -> None:
    cache_path = tmp_path / "llm-cache.json"
    writer = LiveLlmEngine(
        llm_provider=_StubProvider({"role": "assistant", "content": "cached-response"}),
        cache_path=cache_path,
        use_cache=True,
        cache_read=False,
        cache_write=True,
    )
    await writer.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL"))

    reader_inner = _StubProvider({"role": "assistant", "content": "live"})
    reader = LiveLlmEngine(
        llm_provider=reader_inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=True,
        cache_write=False,
    )
    ret = await reader.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL"))
    assert ret.text == "cached-response"
    assert ret.cache_status == "hit"
    assert ret.cache_layer == "provider_cache"
    assert reader_inner.calls == 0


async def test_live_llm_cache_persists_tool_calls(tmp_path) -> None:
    cache_path = tmp_path / "llm-cache.json"
    tool_calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "demo_tool", "arguments": "{}"},
        }
    ]
    inner = _StubProvider(
        {"role": "assistant", "content": None, "tool_calls": tool_calls, "usage": {"total_tokens": 12}}
    )
    engine = LiveLlmEngine(
        llm_provider=inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=False,
        cache_write=True,
        use_tool_loop=True,
    )
    await engine._achat_completion([{"role": "user", "content": "hi"}], api_key="", tools=[{"type": "function"}])

    reader_inner = _StubProvider({"role": "assistant", "content": "miss"})
    reader = LiveLlmEngine(
        llm_provider=reader_inner,
        cache_path=cache_path,
        use_cache=True,
        cache_read=True,
        cache_write=False,
        use_tool_loop=True,
    )
    out = await reader._achat_completion([{"role": "user", "content": "hi"}], api_key="", tools=[{"type": "function"}])
    assert out["tool_calls"][0]["function"]["name"] == "demo_tool"
    assert reader_inner.calls == 0


def test_lookup_preview_falls_back_to_legacy_key_with_one_leaf() -> None:
    preview = "assembled prompt"
    old_key = legacy_preview_cache_key(preview)
    cache = {old_key: "recorded"}
    write_key, entry = lookup_preview_cache(cache, preview, model="m", leaf_count=1)
    assert entry == "recorded"
    assert write_key == bind_route_cache_key(preview, model="m")
    assert write_key != old_key


def test_lookup_preview_ignores_legacy_key_with_several_leaves() -> None:
    preview = "assembled prompt"
    old_key = legacy_preview_cache_key(preview)
    cache = {old_key: "recorded-other-host"}
    write_key, entry = lookup_preview_cache(cache, preview, model="m", leaf_count=2)
    assert entry is None
    assert write_key == bind_route_cache_key(preview, model="m")
    assert old_key in cache


def test_lookup_preview_prefers_routed_key() -> None:
    preview = "assembled prompt"
    write_key = bind_route_cache_key(preview, model="m")
    old_key = legacy_preview_cache_key(preview)
    cache = {old_key: "legacy", write_key: "routed"}
    found_key, entry = lookup_preview_cache(cache, preview, model="m", leaf_count=1)
    assert found_key == write_key
    assert entry == "routed"


def test_canonical_model_id_names_a_model_by_the_catalog_not_by_an_infra() -> None:
    from mas.runtime.engine.llm_model_catalog import canonical_model_id

    served = "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert canonical_model_id("claude-haiku-4-5", served) == "claude-haiku-4-5"
    # an alias of the spec that the catalog does not know falls to the name the infra serves
    assert canonical_model_id("generic-model", "azure/gpt-4o") == "gpt-4o"
    assert canonical_model_id("openai/gpt-4o") == "gpt-4o"
    # a model outside the catalog keeps the name it was asked by
    assert canonical_model_id("my-private-model", "vendor/my-private-model-v2") == "my-private-model"
    assert canonical_model_id(None, "") == ""


def test_cache_key_follows_the_model_and_not_the_endpoint() -> None:
    from types import SimpleNamespace

    from mas.runtime.engine.llm_cache import cache_route_from_engine

    def engine(api_base: str, served: str) -> SimpleNamespace:
        leaf = {"api_base": api_base, "api_key": {"secret": "k"}, "mappings": {"claude-haiku-4-5": served}}
        return SimpleNamespace(model="claude-haiku-4-5", api_base=api_base, llm_proxies={"proxy": leaf})

    litellm = cache_route_from_engine(
        engine("https://litellm.example/v1", "bedrock/global.anthropic.claude-haiku-4-5-v1:0")
    )
    direct = cache_route_from_engine(engine("https://api.anthropic.example/v1", "claude-haiku-4-5-20251001"))
    assert litellm[0] == direct[0] == "claude-haiku-4-5"
    preview = "same prompt"
    assert bind_route_cache_key(preview, model=litellm[0]) == bind_route_cache_key(preview, model=direct[0])
    assert bind_route_cache_key(preview, model="gpt-4o") != bind_route_cache_key(preview, model="claude-haiku-4-5")
