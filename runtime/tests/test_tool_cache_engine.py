#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tool cache and scheduler layers on a real engine: the call identity, the hooks and the return fields."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.schema.egress import InvokeEngineIo


class _Provider:
    """A tool provider with one versioned tool; counts how often the tool really runs."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []

    def tool_hook(self, tool: str, hook: str, *, ctx: Any = None):
        return {"cache_fingerprint": lambda: "v:1"}.get(hook) if tool == "alpha" else None

    async def acall_tool(self, tool: str, arguments: dict[str, Any], **_: Any) -> str:
        self.runs.append(arguments)
        return f"result {arguments}"


class _Llm:
    async def achat_completion(self, **_: object) -> dict[str, str]:
        return {"role": "assistant", "content": "ok"}


def _engine(tmp_path: Path, provider: _Provider) -> LiveLlmEngine:
    engine = LiveLlmEngine(manifest=None, use_cache=False, llm_provider=_Llm(), tool_provider=provider)
    engine.install_tool_pipeline(
        [
            {"layer": "tool_cache", "for": ["tool"], "per": "all", "params": {"cache_dir": str(tmp_path / "c")}},
            {
                "layer": "tool_scheduler",
                "for": ["tool"],
                "per": "all",
                "params": {
                    "state_path": str(tmp_path / "s.json"),
                    "groups": {"g": {"tools": "*", "max_concurrent": 1}},
                },
            },
        ]
    )
    return engine


async def _call(engine: LiveLlmEngine, tool: str, arguments: dict[str, Any], call: int):
    engine.set_scheduled_tool(tool, arguments)
    return await engine.ainvoke(InvokeEngineIo(correlation_id=call, op="TOOL_CALL"))


async def test_a_repeated_call_is_answered_from_the_cache_and_a_live_call_is_scheduled(tmp_path: Path) -> None:
    provider = _Provider()
    engine = _engine(tmp_path, provider)
    first = await _call(engine, "alpha", {"x": 1}, 1)
    second = await _call(engine, "alpha", {"x": 1}, 2)
    assert provider.runs == [{"x": 1}]
    assert (first.cache_status, second.cache_status) == ("miss", "hit")
    assert first.text == second.text == "result {'x': 1}"
    assert first.exec_ms is not None and first.queue_wait_ms is not None and second.exec_ms is None
    assert first.tool_fingerprint == second.tool_fingerprint == "v:1"


async def test_a_tool_without_a_cache_version_always_runs(tmp_path: Path) -> None:
    provider = _Provider()
    engine = _engine(tmp_path, provider)
    await _call(engine, "beta", {}, 1)
    ret = await _call(engine, "beta", {}, 2)
    assert len(provider.runs) == 2 and ret.cache_status is None
