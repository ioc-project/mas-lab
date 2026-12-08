#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A stream ends with a record whose ``complete`` is true; the same fold serves a live and a finished stream."""

from __future__ import annotations

import copy

from mas.lab.controller.ui_stream.bus import EventBus
from mas.lab.controller.ui_stream.ingest import NativeIngest
from mas.lab.controller.ui_stream.metrics import MetricsStore
from mas.lab.controller.ui_stream.refs import DataSourceRef
from mas.lab.plots.folds import fold_chat_event, fold_records

REF = DataSourceRef(scenario="s", test="t", run="r1")


def _topics(bus: EventBus) -> list[str]:
    return [item.topic for item in bus.snapshot(["*"], REF)]


def test_a_record_with_complete_true_seals_its_stream() -> None:
    bus = EventBus()
    ingest = NativeIngest(bus, MetricsStore())
    ingest.ingest(REF, {"kind": "series.loss.tick", "points": [1.0]})
    assert not [t for t in _topics(bus) if t.endswith(".sealed")]
    ingest.ingest(REF, {"kind": "series.loss.tick", "points": [1.0, 0.5], "complete": True})
    ingest.ingest(REF, {"kind": "series.loss.tick", "points": [1.0, 0.5], "complete": True})
    assert [t for t in _topics(bus) if t.endswith(".sealed")] == ["series.loss.sealed"]


def test_a_library_stream_outside_the_built_in_ones_is_sealed_too() -> None:
    bus = EventBus()
    ingest = NativeIngest(bus, MetricsStore())
    ingest.ingest(REF, {"kind": "custom.cake.snapshot", "status": {"round": 1}, "complete": True})
    assert "custom.cake.sealed" in _topics(bus)


def test_a_run_end_event_seals_the_streams_the_controller_folds() -> None:
    bus = EventBus()
    ingest = NativeIngest(bus, MetricsStore())
    ingest.ingest(REF, {"kind": "user_input", "agent_id": "host", "text": "hi", "timestamp": 1.0})
    ingest.ingest(REF, {"kind": "mas_call_end", "agent_id": "host", "timestamp": 2.0})
    assert "custom.chat.sealed" in _topics(bus)


def test_a_live_view_and_a_finished_stream_get_the_same_state() -> None:
    records = [
        {"kind": "user_input", "agent_id": "host", "text": "hi", "timestamp": 1.0},
        {"kind": "llm_call_end", "agent_id": "host", "content": "hello", "timestamp": 2.0},
    ]
    start = {"kind": "chat", "cards": [], "activity": []}
    live = copy.deepcopy(start)
    for record in records:
        live = fold_chat_event(live, record)
    assert fold_records(records, fold_chat_event, copy.deepcopy(start)) == live
