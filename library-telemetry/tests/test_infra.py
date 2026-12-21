#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Infra-manifest (OtelCollector target) tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.telemetry.infra import OtelCollectorTarget, clickhouse_target, otel_collector_target

_MANIFEST = {
    "apiVersion": "mas/v1",
    "kind": "Infra",
    "metadata": {"name": "local-otel"},
    "spec": {
        "targets": [
            {
                "kind": "OtelCollector",
                "endpoint": "http://localhost:4318",
                "protocol": "otlp-http",
                "app_name": "demo",
            },
            {"kind": "Neo4j", "uri": "bolt://localhost:7687"},
        ]
    },
}


def test_resolve_from_dict():
    t = otel_collector_target(_MANIFEST)
    assert isinstance(t, OtelCollectorTarget)
    assert t.endpoint == "http://localhost:4318"
    assert t.app_name == "demo"


def test_resolve_from_json_file(tmp_path):
    p = tmp_path / "infra.json"
    p.write_text(json.dumps(_MANIFEST))
    assert otel_collector_target(p).endpoint == "http://localhost:4318"


def test_shipped_yaml_manifest():
    # The manifest bundled with the library must parse and expose the endpoint.
    manifest = Path(__file__).resolve().parents[1] / "infra" / "local-otel.yaml"
    t = otel_collector_target(manifest)  # needs pyyaml (verify extra)
    assert t.endpoint == "http://localhost:4318"


def test_endpoint_precedence():
    t = OtelCollectorTarget(endpoint="http://from-manifest:4318")
    assert t.resolved_endpoint("http://override:4318") == "http://override:4318"  # arg wins
    assert t.resolved_endpoint() == "http://from-manifest:4318"  # manifest


def test_the_otel_endpoint_order_is_flag_then_infra_then_bound_row_then_connections(tmp_path):
    from mas.ctl.workspace.config import bind_infra_refs
    from mas.lab.connections import bind_user_connections, reset_user_connections
    from mas.library.telemetry.infra import resolve_otel_collector

    manifest = {"targets": [{"kind": "OtelCollector", "endpoint": "http://infra:4318"}]}
    row = _store_file(tmp_path, "    otel: {endpoint: 'http://row:4318', service_name: lab}\n")
    token = bind_user_connections({"connections": {"otel": {"endpoint": "http://conn:4318"}}})
    try:
        assert resolve_otel_collector(manifest, endpoint="http://flag:4318").endpoint == "http://flag:4318"
        assert resolve_otel_collector(manifest).endpoint == "http://infra:4318"
        assert resolve_otel_collector().endpoint == "http://conn:4318"  # nothing bound: connections
        with bind_infra_refs([row]):
            assert resolve_otel_collector(manifest).endpoint == "http://infra:4318"
            bound = resolve_otel_collector()
            assert (bound.endpoint, bound.service_name) == ("http://row:4318", "lab")
            assert resolve_otel_collector(endpoint="http://flag:4318").endpoint == "http://flag:4318"
    finally:
        reset_user_connections(token)


def test_the_setting_is_the_last_endpoint_fallback():
    from mas.library.telemetry.infra import resolve_otel_collector
    from mas.runtime import settings

    with pytest.raises(ValueError, match="no OTLP endpoint"):
        resolve_otel_collector()
    with settings.using({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://from-shell:4318"}):
        assert resolve_otel_collector().endpoint == "http://from-shell:4318"
        assert resolve_otel_collector(endpoint="http://flag:4318").endpoint == "http://flag:4318"


def test_the_clickhouse_order_is_infra_then_bound_row_then_connections_then_default(tmp_path, monkeypatch):
    from mas.ctl.workspace.config import bind_infra_refs
    from mas.lab.connections import bind_user_connections, reset_user_connections
    from mas.library.telemetry.infra import resolve_clickhouse
    from mas.runtime import settings

    row = _store_file(tmp_path, "    clickhouse: {host: row.example, port: 9000}\n")
    assert resolve_clickhouse().resolved_host() == "localhost"  # default
    with settings.using({"CLICKHOUSE_HOST": "from-shell"}):  # the setting is the last fallback
        assert resolve_clickhouse().resolved_host() == "from-shell"
    token = bind_user_connections({"connections": {"clickhouse": {"host": "conn.example", "user": "conn"}}})
    try:
        assert resolve_clickhouse().resolved_host() == "conn.example"
        with bind_infra_refs([row]):
            target = resolve_clickhouse()
            assert (target.host, target.port, target.user) == ("row.example", 9000, "conn")
            infra = {"targets": [{"kind": "ClickHouse", "host": "infra.example"}]}
            assert resolve_clickhouse(infra).host == "infra.example"
    finally:
        reset_user_connections(token)


def test_missing_target_raises():
    with pytest.raises(ValueError):
        otel_collector_target({"kind": "Infra", "spec": {"targets": [{"kind": "Neo4j"}]}})


def test_push_step_uses_infra(tmp_path):
    from mas.library.telemetry.steps.push_otlp import run_push_otlp

    span = {
        "name": "AgentCall",
        "context": {"span_id": "0x1", "trace_id": "0x2"},
        "start_time": "2024-01-01T00:00:00.000000Z",
        "end_time": "2024-01-01T00:00:01.000000Z",
        "attributes": {"mas.boundary": "AgentCall", "application_id": "demo"},
    }
    spans = tmp_path / "s.jsonl"
    spans.write_text(json.dumps(span) + "\n")
    infra = tmp_path / "infra.json"
    infra.write_text(json.dumps(_MANIFEST))
    result = run_push_otlp(spans, infra=infra, dry_run=True)
    assert result["status"] == "dry-run"
    assert result["spans"] == 1


_CANARY = "Hunter2-otel-canary"


@pytest.mark.parametrize(
    "target",
    [
        {"kind": "OtelCollector", "endpoint": f"https://ops:{_CANARY}@collector.example/"},
        {"kind": "OtelCollector", "endpoint": f"https://collector.example/?api_key={_CANARY}"},
        {"kind": "ClickHouse", "host": f"u:{_CANARY}@evil"},
        {"kind": "ClickHouse", "host": "127.0.0.1", "password": _CANARY},
    ],
)
def test_an_infra_file_with_a_credential_is_refused(tmp_path: Path, target: dict) -> None:
    import yaml
    from mas.runtime.secrets import SecretRefError

    path = tmp_path / "infra.yaml"
    path.write_text(yaml.safe_dump({"kind": "Infra", "spec": {"targets": [target]}}), encoding="utf-8")
    for load in (otel_collector_target, clickhouse_target):
        with pytest.raises(SecretRefError) as caught:
            load(path)
        assert str(path) in str(caught.value) and "spec.targets[0]" in str(caught.value)
        assert _CANARY not in str(caught.value)


def test_an_endpoint_override_with_a_credential_is_refused() -> None:
    from mas.library.telemetry.infra import resolve_otel_collector
    from mas.runtime.secrets import SecretRefError

    for infra in (None, _MANIFEST):
        with pytest.raises(SecretRefError, match="endpoint") as caught:
            resolve_otel_collector(infra, endpoint=f"http:/ops:{_CANARY}@collector.example")
        assert _CANARY not in str(caught.value)


def _store_file(tmp_path, stores: str) -> str:
    path = tmp_path / "stores.yaml"
    path.write_text(
        f"apiVersion: infra/v1\nkind: Datastore\nmetadata: {{name: stores}}\nspec:\n  stores:\n{stores}",
        encoding="utf-8",
    )
    return str(path)
