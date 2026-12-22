#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance and context counters, the line fallback reader and the trace-stats execute path."""

from __future__ import annotations

import csv
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.library.lab.steps.extract import trace_stats as ts
from mas.library.standard.lib.observability.trace_io import TraceWriter


def _write(path: Path, events: list[dict], compression: str = "none") -> Path:
    writer = TraceWriter(path, compression=compression)
    for record in events:
        writer.write(record)
    writer.close()
    return path


def _events() -> list[dict]:
    return [
        {"kind": "governance_checked", "timestamp": 10.0},
        {"kind": "governance_event", "timestamp": 10.5, "checks_passed": 3},
        {"kind": "governance_event", "timestamp": 10.6, "checks_passed": 2},
        {"kind": "governance_policy", "timestamp": 10.7, "outcome": "fired"},
        {"kind": "context_part_contributed", "timestamp": 11.0, "token_estimate": 7},
        {"kind": "context_part_contributed", "timestamp": 11.5, "token_estimate": 5},
        {"kind": "llm_call_start", "timestamp": 12.0},
        {"kind": "llm_call_end", "timestamp": 12.5, "tokens_used": {"prompt_tokens": 9, "completion_tokens": 2}},
        {"kind": "tool_call_start", "timestamp": 13.0},
    ]


def test_governance_checks_and_context_tokens_are_counted() -> None:
    stats = ts.empty_trace_stats()
    for event in _events():
        ts.fold_trace_event(stats, event)
    out = ts.public_trace_stats(stats)
    assert out["n_checks_passed"] == 5
    assert out["n_governance_checks"] == 1
    assert out["n_governance_fired"] == 1
    assert out["n_context_parts"] == 2
    assert out["n_context_tokens"] == 12
    assert out["n_llm_calls"] == 1
    assert out["n_tool_calls"] == 1
    assert out["duration_s"] == 3.0


def test_extract_stats_reads_a_zstd_trace(tmp_path: Path) -> None:
    events = _write(tmp_path / "r1" / "traces" / "events.jsonl", _events(), compression="zstd")
    out = ts._extract_stats(events)
    assert out["n_checks_passed"] == 5
    assert out["n_context_tokens"] == 12
    assert out["prompt_tokens"] == 9 and out["completion_tokens"] == 2
    assert out["n_selfref_events"] == 0


def test_extract_stats_falls_back_to_a_line_reader_when_the_batch_reader_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _write(tmp_path / "r1" / "traces" / "events.jsonl", _events())
    expected = ts._extract_stats(events)

    def _broken(*_args, **_kwargs):
        raise RuntimeError("batch reader unavailable")

    monkeypatch.setattr("mas.library.standard.lib.jsonl_iter.iter_jsonl_records", _broken)
    assert ts._extract_stats(events) == expected
    assert expected["n_checks_passed"] == 5


def test_empty_events_file_gives_no_stats(tmp_path: Path) -> None:
    empty = tmp_path / "events.jsonl"
    empty.write_text("\n", encoding="utf-8")
    assert ts._extract_stats(empty) == {}


@pytest.mark.asyncio
async def test_execute_writes_one_row_per_run(tmp_path: Path) -> None:
    _write(tmp_path / "s" / "itemn1" / "r1" / "traces" / "events.jsonl", _events())
    (tmp_path / "s" / "itemn1" / "r1" / ".run_ref").write_text("run-hash\n", encoding="utf-8")
    _write(tmp_path / "s" / "itemn1" / "r2" / "traces" / "events.jsonl", _events())
    # A directory named .run_ref cannot be read as text: the hash is left blank.
    (tmp_path / "s" / "itemn1" / "r2" / ".run_ref").mkdir()
    ctx = ExecutionContext(
        pipeline=SimpleNamespace(config_path=tmp_path / "p.yaml", name="p"),
        output_dir=tmp_path,
        cache_manager=SimpleNamespace(),
    )
    out = await ts.ExtractTraceStatsStep("extract-trace", {}).execute(ctx)

    csv_path = tmp_path / "results" / "trace_stats.csv"
    assert out.files == [csv_path]
    assert out.metadata["rows"] == 2
    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = {r["run"]: r for r in csv.DictReader(fh)}
    assert rows["1"]["run_hash"] == "run-hash"
    assert rows["2"]["run_hash"] == ""
    assert rows["1"]["item_group"] == "nominal"
    assert rows["1"]["n_checks_passed"] == "5"
    assert rows["2"]["n_context_tokens"] == "12"
