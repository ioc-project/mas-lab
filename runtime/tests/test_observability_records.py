#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Records that are not kernel transitions reach ``on_record`` of every bound observability plugin."""

from __future__ import annotations

import contextvars
import json
import logging
from pathlib import Path

import pytest
from mas.runtime.boundary.obs.event_stream import EventStream, reset_event_stream, set_event_stream
from mas.runtime.boundary.obs.observability_plugin import ObservabilityPlugin
from mas.runtime.boundary.obs.operator import ObservabilityOperator
from mas.runtime.boundary.obs.records import publish_record, unbind_plugin


class _Keeps(ObservabilityPlugin):
    def __init__(self) -> None:
        self.records: list[dict] = []

    def on_record(self, record: dict) -> None:
        self.records.append(record)


def test_every_subscribed_plugin_gets_the_record_once_and_the_live_stream_too() -> None:
    op, first, second = ObservabilityOperator(), _Keeps(), _Keeps()
    op.subscribe(first)
    op.subscribe(second)
    stream, live = EventStream(), []
    stream.subscribe(live.append)
    token = set_event_stream(stream)
    try:
        publish_record({"kind": "x.y", "source": "lib"})
    finally:
        reset_event_stream(token)
        op.unsubscribe(first)
        op.unsubscribe(second)
    assert first.records == second.records == live == [{"kind": "x.y", "source": "lib"}]


def test_a_plugin_shared_by_two_operators_gets_the_record_once() -> None:
    one, two, plugin = ObservabilityOperator(), ObservabilityOperator(), _Keeps()
    one.subscribe(plugin)
    two.subscribe(plugin)
    try:
        publish_record({"kind": "a"})
    finally:
        one.unsubscribe(plugin)
        two.unsubscribe(plugin)
    assert plugin.records == [{"kind": "a"}]


def test_an_unsubscribed_plugin_gets_nothing() -> None:
    op, plugin = ObservabilityOperator(), _Keeps()
    op.subscribe(plugin)
    op.unsubscribe(plugin)
    publish_record({"kind": "a"})
    assert plugin.records == []


def test_a_run_context_gets_its_own_plugins_records_only() -> None:
    def run(plugin: _Keeps, kind: str) -> None:
        op = ObservabilityOperator()
        op.subscribe(plugin)
        publish_record({"kind": kind})

    one, two = _Keeps(), _Keeps()
    contextvars.copy_context().run(run, one, "one")
    contextvars.copy_context().run(run, two, "two")
    assert [r["kind"] for r in one.records] == ["one"] and [r["kind"] for r in two.records] == ["two"]
    for plugin in (one, two):  # the process fallback of this test, undone
        unbind_plugin(plugin)


def test_a_failing_plugin_does_not_stop_the_others() -> None:
    class _Breaks(ObservabilityPlugin):
        def on_record(self, record: dict) -> None:
            raise RuntimeError("boom")

    op, bad, good = ObservabilityOperator(), _Breaks(), _Keeps()
    op.subscribe(bad)
    op.subscribe(good)
    try:
        publish_record({"kind": "a"})
    finally:
        op.unsubscribe(bad)
        op.unsubscribe(good)
    assert good.records == [{"kind": "a"}]


def test_the_default_dumps_any_record_as_one_structured_line(caplog: pytest.LogCaptureFixture) -> None:
    class _Plain(ObservabilityPlugin):  # knows nothing of any library
        pass

    plugin = _Plain()
    with caplog.at_level(logging.INFO, logger="mas.runtime.boundary.obs.observability_plugin"):
        plugin.on_record({"kind": "lib.thing", "n": 2, "odd": Path("x")})
    (line,) = [r.getMessage() for r in caplog.records]
    assert json.loads(line)["kind"] == "lib.thing"


def test_an_override_of_write_record_replaces_the_dump() -> None:
    class _Writes(ObservabilityPlugin):
        def __init__(self) -> None:
            self.lines: list[str] = []

        def write_record(self, record: dict) -> None:
            self.lines.append(record["kind"])

    plugin = _Writes()
    plugin.on_record({"kind": "k"})
    assert plugin.lines == ["k"]
