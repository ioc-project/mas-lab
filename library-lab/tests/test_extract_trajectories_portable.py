#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Steps that read ``results.csv`` follow a ``trace_path`` written relative to the file."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.library.lab.steps.extract.trajectories import ExtractTrajectoriesStep
from mas.library.lab.steps.viz.plot_multilevel_trajectory import _discover_primary_trace

_HEADER = "run_id,scenario,item_id,run,group,target_agents,prompt,status,elapsed_ms,trace_path\n"


def _run_dir(root: Path) -> Path:
    events = root / "runs" / "s__item1__r1" / "traces" / "events.jsonl"
    events.parent.mkdir(parents=True)
    events.write_text(json.dumps({"kind": "execution_start", "agent_id": "a", "input": "hi"}) + "\n", encoding="utf-8")
    return events


def _results(root: Path) -> None:
    row = 's__item1__r1,s,1,1,g,"a, b",hi,ok,5,runs/s__item1__r1/traces/events.jsonl\n'
    (root / "results.csv").write_text(_HEADER + row, encoding="utf-8")


def test_the_primary_trace_is_found_from_a_relative_trace_path(tmp_path: Path) -> None:
    events = _run_dir(tmp_path)
    _results(tmp_path)
    assert Path(_discover_primary_trace(SimpleNamespace(output_dir=tmp_path))).resolve() == events.resolve()


def test_the_primary_trace_falls_back_to_a_scan_when_the_csv_names_no_file(tmp_path: Path) -> None:
    events = _run_dir(tmp_path)
    (tmp_path / "results.csv").write_text(_HEADER + "x,s,1,1,g,,hi,ok,5,runs/missing.jsonl\n", encoding="utf-8")
    assert Path(_discover_primary_trace(SimpleNamespace(output_dir=tmp_path))) == events
    assert _discover_primary_trace(SimpleNamespace(output_dir=None)) is None


@pytest.mark.asyncio
async def test_extract_trajectories_reads_a_relative_trace_path_and_splits_the_agent_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _run_dir(tmp_path)
    _results(tmp_path)
    seen: dict = {}

    class _Extractor:
        def __init__(self, trace_path, run_meta):
            seen["trace"], seen["meta"] = Path(trace_path), run_meta

        def extract(self):
            return {"run_id": seen["meta"]["run_id"], "session": {}}

    monkeypatch.setattr("mas.lab.dataset.extractor.TrajectoryExtractor", _Extractor)
    ctx = ExecutionContext(
        pipeline=SimpleNamespace(config_path=tmp_path / "p.yaml", name="p"),
        output_dir=tmp_path,
        cache_manager=SimpleNamespace(),
    )
    out = await ExtractTrajectoriesStep("extract", {}).execute(ctx)
    assert seen["trace"].resolve() == events.resolve()
    assert seen["meta"]["target_agents"] == ["a", "b"]
    assert out.metadata["extracted"] == 1
    assert (events.parent / "agents" / "a.jsonl").is_file()
    assert (tmp_path / "runs" / "s__item1__r1" / "trajectory.json").is_file()
