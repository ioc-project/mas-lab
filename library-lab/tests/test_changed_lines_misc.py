#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Events codec and trajectory extract: a run without a results row, and reading events back."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.lab.infra.datastore import DatastoreSpec
from mas.library.lab.codecs.otel_codecs import FilesystemEventsCodec
from mas.library.lab.steps.extract.trajectories import ExtractTrajectoriesStep


def test_filesystem_events_codec_reads_back_what_it_wrote(tmp_path: Path) -> None:
    codec = FilesystemEventsCodec(DatastoreSpec(path=str(tmp_path / "store")))
    events = [{"kind": "execution_start", "agent_id": "a", "call_id": "c1"}, {"kind": "routing", "agent_id": "b"}]
    codec.encode(events)
    assert codec.decode() == events
    with pytest.raises(FileNotFoundError):
        codec.decode(filename="absent.jsonl")


@pytest.mark.asyncio
async def test_trajectories_for_a_run_without_a_results_row_are_read_from_its_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = tmp_path / "runs" / "s__item2__r3" / "traces" / "events.jsonl"
    events.parent.mkdir(parents=True)
    lines = [
        {"kind": "execution_start", "agent_id": "a", "input": "solve the task"},
        {"kind": "execution_end", "agent_id": "a"},
    ]
    events.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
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

    assert out.metadata["extracted"] == 1
    assert seen["meta"]["run_id"] == "s__item2__r3"
    assert seen["meta"]["prompt"] == "solve the task"
    assert seen["trace"].resolve() == events.resolve()
