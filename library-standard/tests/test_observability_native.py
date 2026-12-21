#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for library-standard observability projection."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from mas.library.standard.lib.observability.emit import JsonlFileEmitter
from mas.library.standard.lib.observability.native.envelope import stamp_envelope_fields
from mas.library.standard.lib.observability.native.transform import NativeObservabilityTransform, TransformContext
from mas.library.standard.lib.observability.trace_io import read_trace_text
from mas.library.standard.plugins.observability.native_plugin import NativeObservabilityPlugin
from mas.runtime.contracts.observability import TransitionEvent


def test_stamp_envelope_fields_llm_call() -> None:
    rec = stamp_envelope_fields({"kind": "llm_call_start", "run_id": "run-1"})
    assert rec["block"] == "execution"
    assert rec["summand"] == "model"
    assert rec["mealy_symbol"] == "LLM_CALL"


def test_stamp_envelope_fields_emits_task_id_only_when_given() -> None:
    with_task = stamp_envelope_fields({"kind": "llm_call_start"}, task_id="task-1")
    assert with_task["task_id"] == "task-1"
    without_task = stamp_envelope_fields({"kind": "llm_call_start"})
    assert "task_id" not in without_task


def test_stamp_envelope_fields_session_id_explicit_wins_over_run_id_fallback() -> None:
    rec = stamp_envelope_fields({"kind": "llm_call_start", "run_id": "run-1"}, session_id="s-1")
    assert rec["session_id"] == "s-1"
    fallback = stamp_envelope_fields({"kind": "llm_call_start", "run_id": "run-1"})
    assert fallback["session_id"] == "session-run-1"


def test_native_plugin_emits_tool_call_with_parent(tmp_path) -> None:
    events_path = tmp_path / "events.jsonl"
    ctx = TransformContext(agent_id="planner", run_id="run-deleg", mas_call_id="mas-1", exec_call_id="exec-1")
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=ctx,
        mas_id="trip-planner",
    )
    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-deleg",
            correlation_id=9,
            call_id="tool-uuid-9",
            parent_call_id="exec-1",
            boundary_kind="engine.io",
            attributes={
                "op": "TOOL_CALL",
                "tool_name": "delegate_to_flights",
                "tool_arguments": {"task": "check"},
            },
        )
    )
    plugin.flush()
    event = json.loads(read_trace_text(events_path).strip())
    assert event["parent_call_id"] == "exec-1"
    assert event["call_id"] == "tool-uuid-9"


def test_native_plugin_emits_session_id_and_task_id_from_the_transition_event(tmp_path) -> None:
    """These come from the TransitionEvent itself (populated by
    ObservabilityOperator, kept in sync with KernelDriver.session_id/
    _current_task_id) — not from NativeObservabilityPlugin.session_id, which
    is an override-only field nothing sets by default."""
    events_path = tmp_path / "events.jsonl"
    ctx = TransformContext(agent_id="planner", run_id="run-1")
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=ctx,
    )
    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-1",
            session_id="live-session-id",
            task_id="live-task-id",
            correlation_id=1,
            boundary_kind="engine.io",
            attributes={"op": "TOOL_CALL", "tool_name": "lookup_schedule"},
        )
    )
    plugin.flush()
    event = json.loads(read_trace_text(events_path).strip())
    assert event["session_id"] == "live-session-id"
    assert event["task_id"] == "live-task-id"


def test_native_plugin_override_field_only_used_when_event_carries_none(tmp_path) -> None:
    events_path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=TransformContext(agent_id="planner", run_id="run-1"),
        session_id="override-session-id",
    )
    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-1",
            correlation_id=1,
            boundary_kind="engine.io",
            attributes={"op": "TOOL_CALL", "tool_name": "lookup_schedule"},
        )
    )
    plugin.flush()
    event = json.loads(read_trace_text(events_path).strip())
    assert event["session_id"] == "override-session-id"


def test_session_execution_start_parents_to_mas_call(tmp_path) -> None:
    events_path = tmp_path / "events.jsonl"
    ctx = TransformContext(agent_id="planner", run_id="run-1", turn_id="t1", mas_call_id="mas-root")
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=ctx,
    )
    plugin.on_transition(
        TransitionEvent(
            contract_id="orchestrator",
            mealy_symbol="user_input",
            phase="event",
            agent_id="planner",
            run_id="run-1",
            boundary_kind="session",
            attributes={"text": "hello", "call_id": f"{ctx.turn_id}-exec"},
        )
    )
    plugin.flush()
    lines = [json.loads(line) for line in read_trace_text(events_path).splitlines()]
    assert lines[0]["kind"] == "execution_start"
    assert lines[0]["parent_call_id"] == "mas-root"


def test_native_plugin_emits_tool_call(tmp_path) -> None:
    events_path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="trip-planner",
    )
    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="planner",
            run_id="run-1",
            correlation_id=3,
            boundary_kind="engine.io",
            attributes={
                "op": "TOOL_CALL",
                "tool_name": "delegate_to_flights",
                "tool_arguments": {"task": "check"},
            },
        )
    )
    plugin.flush()
    event = json.loads(read_trace_text(events_path).strip())
    assert event["kind"] == "tool_call_start"
    assert event["tool_name"] == "delegate_to_flights"
    assert event["mas_id"] == "trip-planner"
    assert event["app_name"] == "trip-planner"


def test_native_plugin_publishes_projected_records_on_event_stream(tmp_path) -> None:
    from mas.runtime.contracts.events import EventStream, reset_event_stream, set_event_stream

    events_path = tmp_path / "events.jsonl"
    stream = EventStream()
    seen: list[dict] = []
    stream.subscribe(seen.append)
    token = set_event_stream(stream)
    try:
        plugin = NativeObservabilityPlugin(
            transforms=[NativeObservabilityTransform()],
            emitters=[JsonlFileEmitter(events_path)],
            context=TransformContext(agent_id="planner", run_id="run-1"),
        )
        plugin.on_transition(
            TransitionEvent(
                contract_id="tool",
                mealy_symbol="TOOL_CALL",
                phase="start",
                agent_id="planner",
                run_id="run-1",
                correlation_id=3,
                boundary_kind="engine.io",
                attributes={"op": "TOOL_CALL", "tool_name": "search"},
            )
        )
    finally:
        reset_event_stream(token)
    assert seen
    assert seen[0]["kind"] == "tool_call_start"
    assert seen[0]["tool_name"] == "search"


def test_jsonl_file_emitter_skips_envelope_kinds_and_truncates(tmp_path) -> None:
    dest = tmp_path / "traces" / "events.jsonl"
    dest.parent.mkdir(parents=True)
    dest.write_text('{"kind":"stale"}\n', encoding="utf-8")
    emitter = JsonlFileEmitter(dest)
    emitter.emit({"kind": "llm_call_end", "n": 1})
    emitter.emit({"kind": "control.structure", "offset": 0})
    emitter.flush()
    lines = [ln for ln in read_trace_text(dest).splitlines() if ln.strip()]
    assert len(lines) == 1
    assert "llm_call_end" in lines[0]
    assert "stale" not in read_trace_text(dest)
    emitter.close()


def test_jsonl_file_emitter_bytes_match_dumps(tmp_path) -> None:
    dest = tmp_path / "events.jsonl"
    records = [{"kind": "llm_call_end", "n": i, "payload": "x"} for i in range(3)]
    emitter = JsonlFileEmitter(dest, compression="none")
    for rec in records:
        emitter.emit(rec)
    emitter.close()
    expected = "".join(json.dumps(rec, default=str) + "\n" for rec in records)
    assert dest.read_bytes() == expected.encode("utf-8")


def test_jsonl_file_emitter_reader_sees_each_line_after_emit(tmp_path) -> None:
    dest = tmp_path / "events.jsonl"
    emitter = JsonlFileEmitter(dest)
    try:
        for n in range(5):
            emitter.emit({"kind": "llm_call_end", "n": n})
            emitter.flush()
            lines = read_trace_text(dest).splitlines()
            assert len(lines) == n + 1
            assert json.loads(lines[-1])["n"] == n
    finally:
        emitter.close()


def test_jsonl_file_emitter_opens_once_and_closes(tmp_path, monkeypatch) -> None:
    dest = tmp_path / "events.jsonl"
    real_open = os.open
    opened: list[tuple[str, int]] = []

    def counting_open(path, flags, *args, **kwargs):  # noqa: ANN001
        fd = real_open(path, flags, *args, **kwargs)
        opened.append((str(path), fd))
        return fd

    monkeypatch.setattr(os, "open", counting_open)
    emitter = JsonlFileEmitter(dest)
    for n in range(20):
        emitter.emit({"kind": "llm_call_end", "n": n})
    fds = [fd for path, fd in opened if Path(path).name == "events.jsonl"]
    assert len(fds) == 1
    os.fstat(fds[0])
    emitter.close()
    emitter.close()
    with pytest.raises(OSError):
        os.fstat(fds[0])


def test_jsonl_file_emitter_emit_after_close_raises(tmp_path) -> None:
    dest = tmp_path / "events.jsonl"
    emitter = JsonlFileEmitter(dest)
    emitter.emit({"kind": "llm_call_end", "n": 0})
    emitter.close()
    with pytest.raises(RuntimeError, match="after close"):
        emitter.emit({"kind": "llm_call_end", "n": 1})
    rows = [json.loads(line) for line in read_trace_text(dest).splitlines()]
    assert [row["n"] for row in rows] == [0]


def test_jsonl_file_emitter_two_emitters_on_one_path_do_not_corrupt_lines(tmp_path) -> None:
    dest = tmp_path / "events.jsonl"
    first = JsonlFileEmitter(dest)
    second = JsonlFileEmitter(dest)
    payload = "x" * 50_000
    for n in range(3):
        first.emit({"kind": "llm_call_end", "who": "first", "n": n, "payload": payload})
        first.flush()
        second.emit({"kind": "llm_call_end", "who": "second", "n": n, "payload": payload})
        second.flush()
    first.close()
    second.close()
    rows = [json.loads(line) for line in read_trace_text(dest).splitlines()]
    assert [(row["who"], row["n"]) for row in rows] == [(who, n) for n in range(3) for who in ("first", "second")]


def test_jsonl_file_emitter_concurrent_lines_do_not_interleave(tmp_path) -> None:
    dest = tmp_path / "events.jsonl"
    emitter = JsonlFileEmitter(dest)
    payload = "abcdefghij" * 20

    def worker(tag: str) -> None:
        for n in range(40):
            emitter.emit({"kind": "llm_call_end", "tag": tag, "n": n, "payload": payload})

    threads = [threading.Thread(target=worker, args=(tag,)) for tag in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    emitter.close()
    lines = read_trace_text(dest).splitlines()
    assert len(lines) == 80
    parsed = [json.loads(line) for line in lines]
    assert {row["tag"] for row in parsed} == {"a", "b"}
    assert all(row["payload"] == payload for row in parsed)


def test_write_record_puts_a_published_record_in_the_events_file(tmp_path) -> None:
    events_path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(events_path)],
        context=TransformContext(agent_id="planner", run_id="run-1"),
        mas_id="trip-planner",
    )
    plugin.write_record({"kind": "identity.verified", "source": "identity", "ts": 2000})
    plugin.flush()
    (row,) = [json.loads(line) for line in read_trace_text(events_path).splitlines()]
    assert (row["category"], row["timestamp"], row["run_id"], row["mas_id"]) == (
        "identity",
        2.0,
        "run-1",
        "trip-planner",
    )


def test_write_record_never_raises_into_the_run(tmp_path) -> None:
    plugin = NativeObservabilityPlugin(
        transforms=[NativeObservabilityTransform()],
        emitters=[JsonlFileEmitter(tmp_path / "events.jsonl")],
        context=TransformContext(agent_id="planner", run_id="run-1"),
    )
    plugin.write_record(None)  # type: ignore[arg-type]  # a record that cannot be written is dropped
    assert not (tmp_path / "events.jsonl").exists() or (tmp_path / "events.jsonl").read_text() == ""


class _Failing:
    def emit(self, record: dict) -> None:
        raise OSError("the disk is full")

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_a_failing_emitter_does_not_stop_the_others_or_raise_into_the_run(tmp_path) -> None:
    # Kills: the first failing emitter making on_transition raise, so the next emitters never got the record.
    path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(emitters=[_Failing(), JsonlFileEmitter(path)], mas_id="m")
    plugin.on_transition(
        TransitionEvent(
            contract_id="tool",
            mealy_symbol="TOOL_CALL",
            phase="start",
            agent_id="a",
            run_id="r",
            correlation_id=1,
            call_id="c1",
            boundary_kind="engine.io",
            attributes={"op": "TOOL_CALL", "tool_name": "t"},
        )
    )
    plugin.close()
    assert read_trace_text(path).strip()
    assert plugin._fanout.failures >= 1


def test_a_record_with_non_string_keys_or_a_cycle_is_written_as_plain_data(tmp_path) -> None:
    path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(emitters=[JsonlFileEmitter(path)], mas_id="m")
    loop: dict = {}
    loop["self"] = loop
    plugin.write_record({"kind": "k", "x": {("a", "b"): 1}, "loop": loop})
    plugin.close()
    (line,) = read_trace_text(path).strip().splitlines()
    rec = json.loads(line)
    assert rec["x"] == {"('a', 'b')": 1}
    assert rec["loop"]["self"] == "<circular>"


def test_a_fan_out_whose_only_emitter_fails_raises_instead_of_losing_the_record(caplog) -> None:
    # Kills: every Exception swallowed, so a run with one failing emitter kept going with no trace and no error.
    from mas.library.standard.lib.observability.emit import FanOutEmitter

    fan = FanOutEmitter(_Failing())
    with pytest.raises(OSError, match="disk is full"):
        fan.emit({"kind": "x"})
    assert fan.failures == 1

    both = FanOutEmitter(_Failing(), _Failing())
    with pytest.raises(OSError):
        both.emit({"kind": "x"})
    assert both.failures == 2


def test_a_fan_out_keeps_isolating_while_one_emitter_works_and_logs_each_distinct_failure(caplog, tmp_path) -> None:
    from mas.library.standard.lib.observability.emit import FanOutEmitter

    class _Other:
        def emit(self, record: dict) -> None:
            raise ValueError("different")

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

    got: list[dict] = []

    class _Good(_Failing):
        def emit(self, record: dict) -> None:
            got.append(record)

    fan = FanOutEmitter(_Failing(), _Other(), _Good())
    with caplog.at_level("DEBUG"):
        fan.emit({"n": 1})
        fan.emit({"n": 2})
    assert [r["n"] for r in got] == [1, 2] and fan.failures == 4
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2  # each distinct failure once at WARNING
    assert sorted(fan.failure_counts.values()) == [2, 2]


def test_emit_after_close_raises_through_a_fan_out(tmp_path) -> None:
    # Kills: an emit after close that vanished in the fan out
    from mas.library.standard.lib.observability.emit import FanOutEmitter

    fan = FanOutEmitter(JsonlFileEmitter(tmp_path / "events.jsonl"))
    fan.close()
    with pytest.raises(Exception):  # noqa: B017  (the writer's own error)
        fan.emit({"kind": "x"})


@pytest.mark.parametrize("bad", [0, -1, True, "10", 1.5])
def test_a_max_bytes_that_is_not_a_positive_integer_is_refused_not_read_as_no_cap(tmp_path, bad) -> None:
    # Kills: `max_bytes: 0` silently turned into "no cap" while the writer itself rejects anything below 1.
    from mas.runtime.spec.obs import ObservabilityBinding

    binding = ObservabilityBinding(
        plugins=["native"], plugin_configs={"native": {"max_bytes": bad}}, events_file=str(tmp_path / "e.jsonl")
    )
    with pytest.raises(ValueError, match="max_bytes"):
        NativeObservabilityPlugin.from_binding(binding, base_dir=tmp_path, agent_id="a")
    ok = ObservabilityBinding(
        plugins=["native"], plugin_configs={"native": {"max_bytes": 1000}}, events_file=str(tmp_path / "e.jsonl")
    )
    NativeObservabilityPlugin.from_binding(ok, base_dir=tmp_path, agent_id="a").close()


def test_plain_data_does_not_copy_a_record_that_is_already_plain() -> None:
    # Kills: a deep copy of every record on the hot path
    from mas.library.standard.lib.observability.plain import plain_data

    rec = {"kind": "x", "n": [1, {"a": None, "b": "s"}], "t": 1.5}
    assert plain_data(rec) is rec
    messy = {"t": (1, 2), 3: {"s": {1}}}
    got = plain_data(messy)
    assert got == {"t": [1, 2], "3": {"s": [1]}} and got is not messy
    loop: dict = {}
    loop["self"] = loop
    assert plain_data(loop) == {"self": "<circular>"}
