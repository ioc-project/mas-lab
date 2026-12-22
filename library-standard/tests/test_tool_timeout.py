#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``timeout_seconds`` of a tool and ``engine.timeout`` cancel a slow tool call and answer it with an error."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

import pytest
from mas.library.standard.lib.tool_document import ToolDocument
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.library.standard.plugins.tools.local import LocalToolProvider
from mas.runtime.driver.executors.tool import aexecute_engine_tool
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.registry.tool_servers import ManifestToolProvider
from mas.runtime.reliability.classes import ClassifiedFailure
from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec
from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel, normalize_runtime_engine_spec
from test_budget_characterization import _Llm


class _Slow:
    """An async tool that sleeps ``delay`` seconds, then answers ``done``."""

    def __init__(self, delay: float, hint: float | None = None) -> None:
        self.delay = delay
        self.hint = hint
        self.finished = False

    def on_collect_tools(self, **_: Any) -> list[dict[str, Any]]:
        return [{"name": "slow", "description": "d", "parameters": {"type": "object", "properties": {}}}]

    def get_timeout_seconds(self) -> float | None:
        return self.hint

    async def on_execute_tool(self, name: str, args: dict[str, Any], **_: Any) -> str:
        await asyncio.sleep(self.delay)
        self.finished = True
        return "done"


def _provider(tool: _Slow, contract: dict[str, Any] | None = None) -> ManifestToolProvider:
    local = LocalToolProvider()
    local._add_instance(tool, {"name": "slow", **(contract or {})})
    return ManifestToolProvider(overlay_providers=[local])


async def _call(provider: ManifestToolProvider, **kw: Any) -> str:
    return await aexecute_engine_tool("slow", arguments={}, tool_provider=provider, **kw)


async def test_no_limit_unless_the_spec_sets_one() -> None:
    tool = _Slow(0.05)
    assert await _call(_provider(tool)) == "done"
    assert tool.finished


async def test_the_manifest_timeout_cancels_the_call() -> None:
    tool = _Slow(5)
    with pytest.raises(ClassifiedFailure, match="timed out after 0.05 s") as caught:
        await _call(_provider(tool, {"timeout_seconds": 0.05}), honour_tool_timeouts=True)
    assert caught.value.code == "TOOL_TIMEOUT"
    assert not tool.finished  # cancelled, not waited for


async def test_a_declared_timeout_is_only_advertised_unless_the_deployment_enforces_it() -> None:
    tool = _Slow(0.1, hint=0.01)
    assert await _call(_provider(tool)) == "done"  # the hint alone bounds nothing
    slow_manifest = _Slow(0.1)
    assert await _call(_provider(slow_manifest, {"timeout_seconds": 0.01})) == "done"


async def test_a_timeout_error_raised_by_the_tool_is_the_tool_own_error() -> None:
    class _Raises(_Slow):
        async def on_execute_tool(self, name: str, args: dict[str, Any], **_: Any) -> str:
            raise TimeoutError("upstream gave up")

    with pytest.raises(Exception, match="upstream gave up") as caught:
        await _call(_provider(_Raises(0)), timeout_s=30)
    assert getattr(caught.value, "code", "") != "TOOL_TIMEOUT"


async def test_the_tool_own_hint_applies_when_the_manifest_sets_none() -> None:
    with pytest.raises(ClassifiedFailure, match="timed out"):
        await _call(_provider(_Slow(5, hint=0.05)), honour_tool_timeouts=True)


async def test_engine_timeout_bounds_a_tool_that_sets_none() -> None:
    with pytest.raises(ClassifiedFailure, match="timed out after 0.05 s"):
        await _call(_provider(_Slow(5)), timeout_s=0.05)


async def test_the_smaller_of_the_two_wins() -> None:
    with pytest.raises(ClassifiedFailure, match="timed out after 0.05 s"):
        await _call(_provider(_Slow(5), {"timeout_seconds": 3600}), timeout_s=0.05, honour_tool_timeouts=True)
    assert (
        await _call(_provider(_Slow(0.01), {"timeout_seconds": 0.05}), timeout_s=3600, honour_tool_timeouts=True)
        == "done"
    )


def test_a_tool_manifest_without_timeout_advertises_none() -> None:
    doc = {"kind": "Tool", "apiVersion": "mas/v1", "metadata": {"name": "t"}, "spec": {"description": "d"}}
    assert "timeout_seconds" not in ToolDocument.from_dict(doc).to_contract_dict("t")
    doc["spec"]["timeout_seconds"] = 7
    assert ToolDocument.from_dict(doc).to_contract_dict("t")["timeout_seconds"] == 7


def test_enforcing_tool_timeouts_is_off_until_the_spec_asks() -> None:
    assert KernelConfig().enforce_tool_timeouts is False
    cfg = apply_runtime_engine_to_kernel(
        KernelConfig(), normalize_runtime_engine_spec({"engine": {"enforce_tool_timeouts": True}})
    )
    assert cfg.enforce_tool_timeouts is True


def test_engine_timeout_reaches_the_kernel_config() -> None:
    cfg = apply_runtime_engine_to_kernel(KernelConfig(), normalize_runtime_engine_spec({"engine": {"timeout": 2.5}}))
    assert cfg.engine_timeout_s == 2.5
    assert KernelConfig().engine_timeout_s is None
    off = apply_runtime_engine_to_kernel(cfg, normalize_runtime_engine_spec({"engine": {"timeout": 0}}))
    assert off.engine_timeout_s is None  # 0 means no limit


class _Tools:
    """What the engine reads: one slow tool, as a provider with a declared limit."""

    def __init__(self) -> None:
        self.runs = 0

    def has_tools(self) -> bool:
        return True

    def list_openai_tools(self, ctx: Any = None) -> list[dict[str, Any]]:  # noqa: ARG002
        spec = {"name": "slow", "description": "d", "parameters": {"type": "object", "properties": {}}}
        return [{"type": "function", "function": spec}]

    def tool_timeout_s(self, tool: str, *, ctx: Any = None) -> float | None:  # noqa: ARG002
        return 0.05

    async def acall_tool(self, name: str, arguments: dict[str, Any], **kwargs: Any) -> str:  # noqa: ARG002
        self.runs += 1
        await asyncio.sleep(5)
        return "never"


class _OneToolThenText(_Llm):
    """First reply asks for the slow tool; the second answers."""

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls > 1:
            return {"role": "assistant", "content": "gave up", "finish_reason": "stop"}
        call = {"id": "c0", "type": "function", "function": {"name": "slow", "arguments": "{}"}}
        return {"role": "assistant", "content": None, "tool_calls": [call], "finish_reason": "tool_calls"}


def test_a_timed_out_tool_is_answered_with_an_error_row_and_the_model_goes_on() -> None:
    logging.disable(logging.CRITICAL)
    try:
        llm, tools = _OneToolThenText(), _Tools()
        spec: dict[str, Any] = {}
        manifest = {"metadata": {"name": "a"}, "spec": spec}
        cfg = replace(build_kernel_config(parse_gov_spec(None), agent_spec=spec), enable_governance=False)
        engine = LiveLlmEngine(
            manifest=manifest,
            llm_provider=llm,
            use_cache=False,
            model="stub",
            use_tool_loop=True,
            tool_provider=tools,
            enforce_tool_timeouts=True,
        )
        instance = RuntimeInstance.from_parts(config=cfg, engine=engine, enable_observability=False)
        trace = instance.run_user_text("go")
        answers = [str(getattr(item, "content", item)) for item in trace.client_responses]
        assert answers == ["gave up"]
        assert llm.calls == 2
        rows = [ex.text for ex in trace.exchanges if ex.kind == "tool_result"]
        assert len(rows) == 1 and "timed out after 0.05 s" in rows[0]
        assert tools.runs == 1
    finally:
        logging.disable(logging.NOTSET)
