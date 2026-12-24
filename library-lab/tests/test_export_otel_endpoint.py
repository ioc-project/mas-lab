#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""export_otel finds its OTLP endpoint in the step config or a bound ``otel`` Datastore row."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from mas.ctl.workspace.config import bind_infra_refs
from mas.library.lab.steps.services import export_otel as eo


def _otel_row(tmp_path) -> str:
    path = tmp_path / "stores.yaml"
    path.write_text(
        "apiVersion: infra/v1\nkind: Datastore\nmetadata: {name: s}\nspec:\n  stores:\n"
        "    otel: {endpoint: 'http://collector:4318'}\n",
        encoding="utf-8",
    )
    return str(path)


def test_otlp_endpoint_is_the_config_then_the_bound_row(monkeypatch, tmp_path) -> None:
    from mas.runtime import settings

    with pytest.raises(ValueError, match="requires 'endpoint'"):
        eo._resolve_endpoint("otlp", {})
    with settings.using({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://from-shell:4318"}):  # the last fallback
        assert eo._resolve_endpoint("otlp", {}) == "http://from-shell:4318"
    with bind_infra_refs([_otel_row(tmp_path)]):
        assert eo._resolve_endpoint("otlp", {}) == "http://collector:4318"
        assert eo._resolve_endpoint("otlp", {"endpoint": "http://own:1"}) == "http://own:1"


def test_a_push_reports_its_status(monkeypatch, tmp_path) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text("{}\n", encoding="utf-8")
    pushed: dict = {}

    def fake_push(**kw):
        pushed.update(kw)
        return {"status": "ok", "spans": 3}

    monkeypatch.setattr("mas.library.telemetry.collector.otlp.push_file", fake_push)
    step = eo.ExportOtelStep(name="x", config={"destination": "otlp", "events_jsonl": "events.jsonl", "dry_run": True})
    ctx = SimpleNamespace(output_dir=tmp_path, template_vars={})
    with bind_infra_refs([_otel_row(tmp_path)]):
        out = asyncio.run(step.execute(ctx))
    assert pushed["endpoint"] == "http://collector:4318" and pushed["dry_run"] is True
    assert out.metadata["status"] == "ok" and out.metadata["spans"] == 3
