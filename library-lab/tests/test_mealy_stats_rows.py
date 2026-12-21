#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Rows and CSV of the Mealy statistics extract, built from a small events file."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.library.lab.steps.extract import mealy_stats as ms
from mas.library.lab.steps.extract.trace_stats import item_group
from mas.library.standard.lib.observability.trace_io import TraceWriter


def _events() -> list[dict]:
    return [
        {"kind": "execution_start", "agent_id": "A", "call_id": "c1", "timestamp": 1.0},
        {"kind": "execution_end", "agent_id": "A", "call_id": "c1", "timestamp": 3.0},
        {"kind": "execution_start", "agent_id": "B", "call_id": "c2", "timestamp": 3.0},
        {"kind": "llm_call_end", "agent_id": "A", "latency_ms": 10.0},
        {"kind": "llm_call_end", "agent_id": "A", "latency_ms": 20.0},
        {"kind": "tool_call_end", "agent_id": "A", "latency_ms": 5.0},
        {"kind": "processing_call_end", "agent_id": "A", "latency_ms": 4.0},
        {"kind": "governance_event", "agent_id": "A", "hook": "pre_tool_call", "outcome": "fired"},
        {"kind": "governance_event", "agent_id": "A", "hook": "pre_execution", "outcome": "passed"},
        {"kind": "governance_event", "agent_id": "A", "hook": "made_up_hook", "outcome": "fired"},
        {"kind": "governance_event", "agent_id": "B", "hook": "pre_agent_communication", "outcome": "fired"},
        {"kind": "governance_event", "agent_id": "B", "hook": "user_output", "outcome": "passed"},
        {"kind": "routing", "source_agent_id": "A", "target_agent_id": "C"},
        {"kind": "context_part_contributed", "agent_id": "A", "token_estimate": 7},
        {"kind": "context_part_contributed", "agent_id": "A", "token_estimate": 3},
    ]


def _write(path: Path, events: list[dict], compression: str = "none") -> Path:
    writer = TraceWriter(path, compression=compression)
    for record in events:
        writer.write(record)
    writer.close()
    return path


def _by_agent(rows: list[dict]) -> dict[str, dict]:
    return {r["agent_id"]: r for r in rows}


def test_rows_aggregate_latency_calls_governance_routing_and_context(tmp_path: Path) -> None:
    events = _write(tmp_path / "s" / "itemn1" / "r1" / "traces" / "events.jsonl", _events())
    rows = _by_agent(ms._extract_mealy_rows("s", "itemn1", 1, events, write_per_run_json=False))

    assert set(rows) == {"A", "B", "C"}
    a = rows["A"]
    assert (a["scenario"], a["item"], a["item_group"], a["run"]) == ("s", "itemn1", "nominal", 1)
    assert a["execution_ms"] == 2000.0
    assert (a["llm_calls"], a["llm_total_ms"], a["llm_mean_ms"]) == (2, 30.0, 15.0)
    assert (a["tool_calls"], a["tool_total_ms"], a["tool_mean_ms"]) == (1, 5.0, 5.0)
    assert (a["sm_calls"], a["sm_total_ms"]) == (1, 4.0)
    assert a["gov_pre_tool_call_n"] == 1 and a["gov_pre_tool_call_fired"] == 1
    assert a["gov_pre_execution_n"] == 1 and a["gov_pre_execution_fired"] == 0
    assert a["gov_other_n"] == 1 and a["gov_other_fired"] == 1  # unknown hook folds into "other"
    assert (a["routing_sent"], a["routing_received"]) == (1, 0)
    assert (a["context_parts"], a["context_tokens"]) == (2, 10)

    b = rows["B"]
    assert b["execution_ms"] == 0.0  # no execution_end: unpaired span
    assert b["llm_mean_ms"] == 0.0 and b["tool_mean_ms"] == 0.0
    assert b["gov_pre_agent_comm_n"] == 1 and b["gov_pre_agent_comm_fired"] == 1
    assert b["gov_user_output_n"] == 1 and b["gov_user_output_fired"] == 0

    c = rows["C"]  # seen only as a routing target
    assert (c["routing_sent"], c["routing_received"], c["llm_calls"]) == (0, 1, 0)


def test_per_run_json_is_written_next_to_the_run(tmp_path: Path) -> None:
    events = _write(tmp_path / "s" / "item1" / "r2" / "traces" / "events.jsonl", _events(), compression="zstd")
    rows = ms._extract_mealy_rows("s", "item1", 2, events, write_per_run_json=True)
    payload = json.loads((events.parent.parent / "mealy_stats.json").read_text(encoding="utf-8"))
    assert payload["scenario"] == "s" and payload["item"] == "item1" and payload["run"] == 2
    assert [r["agent_id"] for r in payload["agents"]] == [r["agent_id"] for r in rows]


def test_unreadable_events_give_no_rows(tmp_path: Path) -> None:
    bad = tmp_path / "missing" / "events.jsonl"
    assert ms._extract_mealy_rows("s", "item1", 1, bad, write_per_run_json=False) == []


def test_item_group_and_run_index() -> None:
    assert item_group("itemf-budget") == "fault"
    assert item_group("itemr3") == "recall"
    assert item_group("itemc1") == "combination"
    assert item_group("itemg1") == "guardrail"
    assert item_group("other") == "other"
    assert ms._run_index("r12") == 12
    assert ms._run_index("none") == 0


@pytest.mark.asyncio
async def test_execute_writes_the_csv_with_run_hashes(tmp_path: Path) -> None:
    _write(tmp_path / "s" / "itemn1" / "r1" / "traces" / "events.jsonl", _events())
    (tmp_path / "s" / "itemn1" / "r1" / ".run_ref").write_text("hash-1\n", encoding="utf-8")
    # A directory named .run_ref cannot be read as text: the hash is left blank.
    _write(tmp_path / "s" / "itemn1" / "r2" / "traces" / "events.jsonl", _events())
    (tmp_path / "s" / "itemn1" / "r2" / ".run_ref").mkdir()
    ctx = ExecutionContext(
        pipeline=SimpleNamespace(config_path=tmp_path / "p.yaml", name="p"),
        output_dir=tmp_path,
        cache_manager=SimpleNamespace(),
    )
    config = {"scenarios": ["s"], "item_glob": "item*", "run_glob": "r*", "write_per_run_json": False}
    out = await ms.ExtractMealyStatsStep("extract-mealy", config).execute(ctx)

    csv_path = tmp_path / "results" / "mealy_stats.csv"
    assert out.files == [csv_path]
    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert out.metadata["rows"] == len(rows) == 6  # three agents per run, two runs
    hashes = {(r["run"], r["agent_id"]): r["run_hash"] for r in rows}
    assert hashes[("1", "A")] == "hash-1"
    assert hashes[("2", "A")] == ""
    assert not (tmp_path / "s" / "itemn1" / "r1" / "mealy_stats.json").exists()
