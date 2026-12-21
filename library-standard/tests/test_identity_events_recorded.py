#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Identity events reach the run's ``events.jsonl`` through the observability contract, once, and stay value-free."""

from __future__ import annotations

import contextvars
import json
from pathlib import Path

from mas.library.standard.lib.identity import observe
from mas.library.standard.lib.observability.emit import JsonlFileEmitter
from mas.library.standard.lib.observability.trace_io import read_trace_text
from mas.library.standard.plugins.observability.native_plugin import NativeObservabilityPlugin
from mas.runtime.contracts.events import EventStream, reset_event_stream, set_event_stream
from mas.runtime.driver.obs_tap import ObservabilityOperator


def _plugin(path: Path) -> tuple[NativeObservabilityPlugin, ObservabilityOperator]:
    plugin = NativeObservabilityPlugin(emitters=[JsonlFileEmitter(path)], mas_id="app")
    op = ObservabilityOperator()
    op.subscribe(plugin)  # what a run does with its plugin set
    return plugin, op


def test_an_identity_event_is_written_to_events_jsonl_and_published_once(tmp_path: Path) -> None:
    path = tmp_path / "traces" / "events.jsonl"
    plugin, op = _plugin(path)
    stream, live = EventStream(), []
    stream.subscribe(live.append)
    token = set_event_stream(stream)
    try:
        event = observe.emit(
            "identity.present", actor="desk", record="rec", outcome="denied", code="credential_revoked"
        )
        plugin.flush()
    finally:
        reset_event_stream(token)
        op.unsubscribe(plugin)
        plugin.close()
    assert live == [event]  # the stream (and a lab's channel behind it) gets it once
    (line,) = read_trace_text(path).splitlines()
    row = json.loads(line)
    assert (row["kind"], row["category"], row["code"], row["actor"]) == (
        "identity.present",
        "identity",
        "credential_revoked",
        "desk",
    )
    observe.validate_event({k: v for k, v in row.items() if k not in {"category", "timestamp", "run_id", "mas_id"}})


def test_two_runs_in_one_process_keep_their_own_identity_events(tmp_path: Path) -> None:
    def run(name: str) -> None:  # a lab run: its own context, its own plugin
        plugin, op = _plugin(tmp_path / f"{name}.jsonl")
        observe.emit("identity.gate", actor=name, outcome="ok")
        plugin.flush()
        op.unsubscribe(plugin)
        plugin.close()

    contextvars.copy_context().run(run, "one")
    contextvars.copy_context().run(run, "two")
    for name in ("one", "two"):
        assert [json.loads(x)["actor"] for x in read_trace_text(tmp_path / f"{name}.jsonl").splitlines()] == [name]


def test_no_plugin_bound_means_nothing_is_written_and_nothing_fails() -> None:
    observe.emit("identity.revoke", actor="desk", record="rec")
