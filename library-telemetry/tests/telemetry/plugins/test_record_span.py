#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The OTel plugin dumps any record a library publishes as a ``Record`` point span."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.standard.lib.observability.native.transform import TransformContext
from mas.library.telemetry.plugins.otel_plugin import create_otel_plugin
from mas.runtime.boundary.obs.operator import ObservabilityOperator
from mas.runtime.boundary.obs.records import publish_record


def test_a_published_record_becomes_a_record_span(tmp_path: Path) -> None:
    spans = tmp_path / "spans.jsonl"
    plugin = create_otel_plugin(
        spans_path=spans,
        context=TransformContext(agent_id="a", run_id="r"),
        mas_id="app",
        app_name="app",
        converter_profile="raw",
    )
    op = ObservabilityOperator()
    op.subscribe(plugin)
    try:
        publish_record({"kind": "lib.thing", "source": "lib", "ts": 1_700_000_000_000, "n": 3})
        plugin.flush()
    finally:
        op.unsubscribe(plugin)
        plugin.close()
    rows = [json.loads(x) for x in spans.read_text().splitlines() if x.strip()]
    (span,) = [s for s in rows if s["name"] == "Record"]
    attrs = span["attributes"]
    assert (attrs["mas.record.kind"], attrs["mas.record.source"]) == ("lib.thing", "lib")
    assert json.loads(attrs["mas.record.content"])["n"] == 3
