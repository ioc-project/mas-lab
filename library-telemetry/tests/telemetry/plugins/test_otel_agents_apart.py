#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One OTel sink fed the events of several agents: each span names the agent, session and task of its event, agents
do not share calls, threads do not mix them, and a record with odd keys never raises into the run."""

from __future__ import annotations

import dataclasses
import json
import threading
from pathlib import Path

from mas.library.standard.lib.observability.native.transform import TransformContext
from mas.library.telemetry.plugins.otel_plugin import create_otel_plugin
from mas.runtime.boundary.obs.transition import TransitionEvent

AGENTS = ("planner", "worker", "critic")


def _plugin(tmp_path: Path):
    return create_otel_plugin(
        spans_path=tmp_path / "spans.jsonl",
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="app",
        app_name="app",
    )


def _call(i: int, agent: str) -> list[TransitionEvent]:
    start = TransitionEvent(
        contract_id="tool",
        mealy_symbol="TOOL_CALL",
        phase="start",
        agent_id=agent,
        run_id="run-1",
        session_id=f"session-{agent}",
        task_id=f"task-{agent}",
        correlation_id=i,
        call_id=f"call-{agent}-{i}",
        boundary_kind="engine.io",
        attributes={"op": "TOOL_CALL", "tool_name": "lookup", "tool_arguments": {"q": i}},
    )
    return [
        start,
        dataclasses.replace(start, boundary_kind="engine.io.return", attributes={"op": "TOOL_CALL", "text": "ok"}),
    ]


def _tool_spans(tmp_path: Path, plugin) -> dict[str, dict]:
    plugin.flush()
    rows = [json.loads(x) for x in (tmp_path / "spans.jsonl").read_text().splitlines() if x.strip()]
    return {
        r["attributes"]["mas.call.id"]: r["attributes"]
        for r in rows
        if r["attributes"].get("mas.boundary") == "ToolCall"
    }


def test_a_span_names_the_agent_session_and_task_of_its_event(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path)
    try:
        for i, agent in enumerate(AGENTS, start=1):
            for event in _call(i, agent):
                plugin.on_transition(event)
        spans = _tool_spans(tmp_path, plugin)
    finally:
        plugin.close()
    assert len(spans) == len(AGENTS)
    for i, agent in enumerate(AGENTS, start=1):
        attrs = spans[f"call-{agent}-{i}"]
        assert attrs["mas.agent.id"] == agent
        assert attrs["mas.task.id"] == f"task-{agent}"
        assert attrs["session.id"].endswith(f"session-{agent}")


def test_agents_with_the_same_correlation_id_are_not_one_call(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path)
    try:
        for agent in AGENTS:
            for event in _call(1, agent):
                plugin.on_transition(event)
        spans = _tool_spans(tmp_path, plugin)
    finally:
        plugin.close()
    assert sorted(spans) == sorted(f"call-{a}-1" for a in AGENTS)
    assert {a["mas.agent.id"] for a in spans.values()} == set(AGENTS)


def test_threads_feeding_the_sink_lose_and_mix_nothing(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path)
    errors: list[BaseException] = []

    def run(agent: str) -> None:
        try:
            for i in range(1, 31):
                for event in _call(i, agent):
                    plugin.on_transition(event)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(a,)) for a in AGENTS]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        spans = _tool_spans(tmp_path, plugin)
    finally:
        plugin.close()
    assert not errors
    assert len(spans) == 30 * len(AGENTS)
    for call, attrs in spans.items():
        assert call.startswith(f"call-{attrs['mas.agent.id']}-")


def test_a_record_with_keys_that_are_not_strings_does_not_raise(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path)
    try:
        plugin.write_record({"kind": "k", "x": {("a", "b"): 1, 2: [{("c",): None}]}})
        plugin.write_record({"kind": "k", "loop": (lambda d: d.setdefault("self", d) and d)({})})
    finally:
        plugin.close()
