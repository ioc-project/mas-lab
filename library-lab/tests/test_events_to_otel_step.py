#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""events_to_otel replays an events file into spans, finds its traces, and says what it lacks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.library.lab.steps.services import events_to_otel as step_mod


def _ctx(tmp_path: Path) -> SimpleNamespace:
    def step_dir(name: str) -> Path:
        return tmp_path / "steps" / name

    return SimpleNamespace(output_dir=tmp_path, template_vars={}, step_outputs={}, get_step_output_dir=step_dir)


def _run(config: dict, ctx: SimpleNamespace):
    return asyncio.run(step_mod.EventsToOtelStep(name="otel", config=config).execute(ctx))


def _fake_replay(monkeypatch: pytest.MonkeyPatch, *, available: bool = True) -> list[tuple]:
    calls: list[tuple] = []

    def replay(events_path, out_path, **kw):
        calls.append((Path(events_path), Path(out_path), kw))
        Path(out_path).write_text("{}\n", encoding="utf-8")
        return 2

    monkeypatch.setattr("mas.library.telemetry.conversion.exporter.OTEL_AVAILABLE", available)
    monkeypatch.setattr("mas.library.telemetry.conversion.replay.replay_events_file", replay)
    return calls


def test_an_events_file_is_replayed_into_spans(monkeypatch, tmp_path) -> None:
    calls = _fake_replay(monkeypatch)
    events = tmp_path / "events.jsonl"
    events.write_text("{}\n", encoding="utf-8")
    out = _run({"events_jsonl": "events.jsonl", "service_name": "svc"}, _ctx(tmp_path))
    assert out.metadata["events_processed"] == 2 and out.metadata["trace_count"] == 1
    assert calls[0][0] == events.resolve() and calls[0][2]["service_name"] == "svc"
    assert Path(out.data["otel_path"]).read_text(encoding="utf-8") == "{}\n"


def test_a_scenario_dir_is_searched_for_events(monkeypatch, tmp_path) -> None:
    calls = _fake_replay(monkeypatch)
    events = tmp_path / "scn" / "item1" / "r1" / "traces" / "events.jsonl"
    events.parent.mkdir(parents=True)
    events.write_text("{}\n", encoding="utf-8")
    (tmp_path / "scn" / "item1" / "notes").mkdir()
    out = _run({"scenario_dir": str(tmp_path / "scn")}, _ctx(tmp_path))
    assert out.metadata["trace_count"] == 1 and calls[0][0] == events.resolve()


def test_without_the_otel_sdk_it_says_so(monkeypatch, tmp_path) -> None:
    _fake_replay(monkeypatch, available=False)
    with pytest.raises(RuntimeError, match="opentelemetry-sdk"):
        _run({}, _ctx(tmp_path))


def test_without_any_events_it_names_the_step(monkeypatch, tmp_path) -> None:
    _fake_replay(monkeypatch)
    with pytest.raises(FileNotFoundError, match="no events.jsonl found"):
        _run({}, _ctx(tmp_path / "empty"))


def test_a_copy_needs_a_replay_to_copy(monkeypatch, tmp_path) -> None:
    _fake_replay(monkeypatch)
    with pytest.raises(FileNotFoundError, match="copy_from_replay"):
        _run({"copy_from_replay": True}, _ctx(tmp_path))
