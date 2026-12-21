#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Seeding an llm_cache file from traces: the imported keys are the keys the live layer wrote."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.standard.lib.llm.cache import load_cache
from mas.library.standard.lib.llm_cache_import import import_llm_traces
from mas.library.standard.lib.observability.emit import JsonlFileEmitter
from mas.library.standard.lib.observability.native.transform import NativeObservabilityTransform, TransformContext
from mas.library.standard.plugins.infra.llm_cache import LlmCacheMiddleware
from mas.library.standard.plugins.observability.native_plugin import NativeObservabilityPlugin
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.schema.ingress import EngineIoReturn, ToolCallSpec

TOOLS = [{"type": "function", "function": {"name": "search"}}]


class _Engine:
    """What the driver sees: the simulated model's description and request, answered through the cache layer."""

    capabilities = frozenset({"llm"})

    def __init__(self, sim, layer) -> None:
        self._sim, self._layer = sim, layer

    def describe(self):
        return self._sim.describe()

    async def aexchange_snapshot(self, op: str, *, correlation_id: int = 0):
        return await self._sim.aexchange_snapshot(op, correlation_id=correlation_id)

    async def ainvoke(self, io):
        return await self._layer.ainvoke(io)


def _record(tmp_path: Path, script: dict[int, EngineIoReturn], *, tools=TOOLS, messages=None) -> tuple[Path, Path]:
    """One run of a real driver with a recording llm_cache; returns the live cache file and the run dir."""
    run = tmp_path / "run"
    (run / "traces").mkdir(parents=True)
    (run / "result.json").write_text(json.dumps({"status": "ok"}))
    live = tmp_path / "live.json"
    sim = SimulatedEngine(
        model="openai/gpt-4o",
        llm_messages=messages or [{"role": "user", "content": "find acme"}],
        llm_tools=tools,
        script=script,
    )
    layer = LlmCacheMiddleware.wrap(sim, {"cache_path": str(live)}, call_kinds=("llm",))
    inst = RuntimeInstance.from_parts(engine=_Engine(sim, layer))
    obs = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(run / "traces" / "events.jsonl")],
        context=TransformContext(agent_id="a", run_id="r"),
    )
    inst.driver.observability.subscribe(obs)
    inst.capture_session_baseline()
    inst.run_user_text("find acme")
    obs.flush()
    obs.close()
    return live, run


def _answer(next_step: str = "STOP", **kw) -> EngineIoReturn:
    return EngineIoReturn(correlation_id=1, response_kind="MODEL_TEXT", next_step=next_step, **kw)


def test_a_text_answer_is_imported_under_the_key_the_live_layer_wrote(tmp_path: Path) -> None:
    live, run = _record(tmp_path, {1: _answer(text="done", finish_reason="stop")})
    imported = tmp_path / "imported.json"
    report = import_llm_traces(run, cache_path=imported)
    assert report.imported == 1
    assert load_cache(imported) == load_cache(live) != {}


def test_an_entry_records_the_model_it_was_stored_for(tmp_path: Path) -> None:
    from mas.library.standard.lib.llm.cache import entry_model

    live, run = _record(tmp_path, {1: _answer(text="done", finish_reason="stop")})
    (stored,) = load_cache(live).values()
    assert entry_model(stored) != ""
    assert entry_model("a plain string") == ""


@pytest.mark.parametrize(
    "answer",
    [
        _answer("TOOL_CALL", tool_name="search", tool_arguments={"q": "acme"}, usage={"total_tokens": 9}),
        _answer(
            "PARALLEL_TOOL_CALLS",
            parallel_tools=(
                ToolCallSpec(tool_name="search", tool_arguments={"q": "a"}),
                ToolCallSpec(tool_name="search", tool_arguments={"q": "b"}),
            ),
        ),
    ],
    ids=["one-tool-call", "parallel-tool-calls"],
)
def test_tool_calls_are_imported_as_the_live_layer_stored_them(tmp_path: Path, answer: EngineIoReturn) -> None:
    live, run = _record(tmp_path, {1: answer})
    imported = tmp_path / "imported.json"
    import_llm_traces(run, cache_path=imported)
    assert load_cache(imported) == load_cache(live) != {}


def test_failed_runs_failed_calls_and_other_models_are_skipped(tmp_path: Path) -> None:
    _live, run = _record(tmp_path, {1: _answer(text="done")})
    out = tmp_path / "x.json"
    assert import_llm_traces(run, cache_path=out, models=["other-model"]).imported == 0
    assert import_llm_traces(run, cache_path=out, dry_run=True).imported == 1 and not out.exists()
    (run / "result.json").write_text(json.dumps({"status": "error"}))
    report = import_llm_traces(run, cache_path=out)
    assert report.imported == 0 and "run incomplete or failed" in "".join(report.lines())


def test_an_entry_already_in_the_cache_is_kept(tmp_path: Path) -> None:
    live, run = _record(tmp_path, {1: _answer(text="done")})
    report = import_llm_traces(run, cache_path=live)
    assert report.imported == 0 and "already cached" in "".join(report.lines())
