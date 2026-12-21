#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Rows and CSV of the sys_stats extract: plugin rows, summary rows and overhead percentage."""

from __future__ import annotations

import csv
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.library.lab.steps.extract import sys_stats as ss
from mas.library.standard.lib.observability.trace_io import TraceWriter


def _write(path: Path, events: list[dict], compression: str = "none") -> Path:
    writer = TraceWriter(path, compression=compression)
    for record in events:
        writer.write(record)
    writer.close()
    return path


def _events() -> list[dict]:
    plugin = {
        "plugin": "P",
        "hook": "pre_llm_call",
        "contract": "ModelContract",
        "role": "governance",
        "calls": 2,
        "total_ms": 30,
        "avg_ms": 15,
        "max_ms": 20,
        "errors": 1,
        "denials": 0,
    }
    return [
        {
            "kind": "sys_stats",
            "agent_id": "A",
            "stats": {
                "run_elapsed_ms": 1000,
                "plugin_overhead_ms": 50,
                "llm_ms": 600,
                "tool_ms": 100,
                "total_plugin_calls": 4,
                "total_llm_calls": 2,
                "plugins": [plugin],
            },
        },
        {"kind": "sys_stats", "agent_id": "B", "stats": {"plugin_overhead_ms": 9}},
        {"kind": "execution_end", "agent_id": "A"},
    ]


def test_plugin_rows_carry_timing_and_the_overhead_percentage(tmp_path: Path) -> None:
    events = _write(tmp_path / "traces" / "events.jsonl", _events())
    rows = ss._extract_sys_stats_rows("s", "item1", 3, events)

    assert len(rows) == 2
    a = rows[0]
    assert (a["scenario"], a["item"], a["run"], a["agent_id"]) == ("s", "item1", 3, "A")
    assert a["run_elapsed_ms"] == 1000.0
    assert a["plugin_overhead_ms"] == 50.0
    assert a["plugin_overhead_pct"] == 5.0
    assert (a["llm_ms"], a["tool_ms"]) == (600.0, 100.0)
    assert (a["total_plugin_calls"], a["total_llm_calls"]) == (4, 2)
    assert (a["plugin"], a["hook"], a["contract"], a["role"]) == ("P", "pre_llm_call", "ModelContract", "governance")
    assert (a["calls"], a["total_ms"], a["avg_ms"], a["max_ms"], a["errors"], a["denials"]) == (
        2,
        30.0,
        15.0,
        20.0,
        1,
        0,
    )


def test_an_agent_without_plugins_or_elapsed_time_gets_one_summary_row(tmp_path: Path) -> None:
    events = _write(tmp_path / "traces" / "events.jsonl", _events())
    summary = ss._extract_sys_stats_rows("s", "item1", 3, events)[1]
    assert summary["agent_id"] == "B"
    assert summary["plugin"] == "" and summary["hook"] == ""
    assert summary["calls"] == 0 and summary["total_ms"] == 0.0
    assert summary["plugin_overhead_pct"] == 0.0  # no elapsed time: no division


def test_unreadable_events_give_no_rows(tmp_path: Path) -> None:
    assert ss._extract_sys_stats_rows("s", "item1", 1, tmp_path / "gone.jsonl") == []


@pytest.mark.asyncio
async def test_execute_writes_the_csv_with_run_hashes(tmp_path: Path) -> None:
    _write(tmp_path / "s" / "item1" / "r1" / "traces" / "events.jsonl", _events(), compression="zstd")
    (tmp_path / "s" / "item1" / "r1" / ".run_ref").write_text("abc\n", encoding="utf-8")
    # A directory named .run_ref cannot be read as text: the hash is left blank.
    _write(tmp_path / "s" / "item1" / "r2" / "traces" / "events.jsonl", _events())
    (tmp_path / "s" / "item1" / "r2" / ".run_ref").mkdir()
    ctx = ExecutionContext(
        pipeline=SimpleNamespace(config_path=tmp_path / "p.yaml", name="p"),
        output_dir=tmp_path,
        cache_manager=SimpleNamespace(),
    )
    out = await ss.ExtractSysStatsStep("extract-sys", {}).execute(ctx)

    csv_path = tmp_path / "results" / "sys_stats.csv"
    assert out.files == [csv_path]
    assert out.metadata["rows"] == 4
    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    hashes = {(r["run"], r["agent_id"]): r["run_hash"] for r in rows}
    assert hashes[("1", "A")] == "abc"
    assert hashes[("2", "A")] == ""
