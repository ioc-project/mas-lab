#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Infra manifest — *where* a span set serializes.

An **infra manifest** declares the serialization targets a run can push to. This
library owns the ``OtelCollector`` target kind (the telemetry counterpart of the
``Neo4j`` target that ``library-kg`` owns): it tells :func:`push`/``export`` steps
which OTLP endpoint to send spans to.

Manifest shape (``kind: Infra``)::

    apiVersion: mas/v1
    kind: Infra
    metadata:
      name: local-otel
    spec:
      targets:
        - kind: OtelCollector
          endpoint: http://localhost:4318      # OTLP HTTP/JSON base URL
          protocol: otlp-http                  # only otlp-http today
          app_name: my-app                     # optional application_id override

Resolution precedence for the endpoint: explicit call arg → this manifest's
``endpoint`` → the ``otel`` row of the bound ``kind: Datastore`` infra → the user
connections file → the ``OTEL_EXPORTER_OTLP_ENDPOINT`` setting. ClickHouse read-back is the same
with the ``clickhouse`` row and the ``CLICKHOUSE_*`` settings. No environment variable is read
here: the stable configuration is the spec; the settings are what the command line read from the
shell, the last fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from mas.runtime import settings
from mas.runtime.secrets import load_checked_document

OTEL_COLLECTOR_KIND = "OtelCollector"
CLICKHOUSE_KIND = "ClickHouse"


@dataclass(frozen=True)
class OtelCollectorTarget:
    """A resolved OTLP collector serialization target."""

    endpoint: str
    protocol: str = "otlp-http"
    service_name: str = ""
    app_name: str = ""

    def resolved_endpoint(self, override: Optional[str] = None) -> str:
        """Endpoint with precedence: *override* → this target → the ``OTEL_EXPORTER_OTLP_ENDPOINT`` setting."""
        return override or self.endpoint or settings.get("OTEL_EXPORTER_OTLP_ENDPOINT")


@dataclass(frozen=True)
class ClickHouseTarget:
    """A resolved ClickHouse read-back target (collector persistence)."""

    host: str = ""
    port: int = 0
    database: str = ""
    user: str = ""
    password: object = None
    table: str = "otel_traces"
    uri: str = ""

    def resolved_host(self) -> str:
        return self.host or settings.get("CLICKHOUSE_HOST") or "localhost"

    def resolved_port(self) -> int:
        return self.port or int(settings.get("CLICKHOUSE_PORT") or 8123)

    def resolved_database(self) -> str:
        return self.database or settings.get("CLICKHOUSE_DATABASE") or "default"

    def resolved_user(self) -> str:
        return self.user or settings.get("CLICKHOUSE_USER") or "default"


def resolve_otel_collector(
    infra: str | Path | Dict[str, Any] | None = None,
    *,
    endpoint: str | None = None,
) -> OtelCollectorTarget:
    """Resolve an OTel collector.

    Precedence: *endpoint* → *infra* manifest → the bound ``otel`` Datastore row → the user connections.
    """
    from mas.lab.connections import bound_row, resolve_otel_endpoint
    from mas.runtime.secrets.url import check_url_has_no_credentials

    if endpoint:
        check_url_has_no_credentials(endpoint, field="endpoint")
    target = otel_collector_target(infra) if infra is not None else OtelCollectorTarget(endpoint="")
    resolved = (endpoint or target.endpoint or resolve_otel_endpoint()).strip()
    if not resolved:
        raise ValueError(
            "no OTLP endpoint: pass endpoint=, an infra= manifest, or declare an 'otel' row in a bound "
            "`kind: Datastore` infra"
        )
    row = bound_row("otel") if infra is None else {}
    return OtelCollectorTarget(
        endpoint=resolved,
        protocol=target.protocol if infra is not None else "otlp-http",
        service_name=target.service_name or str(row.get("service_name") or ""),
        app_name=target.app_name or str(row.get("app_name") or ""),
    )


def resolve_clickhouse(
    infra: str | Path | Dict[str, Any] | None = None,
) -> ClickHouseTarget:
    """Resolve ClickHouse: the *infra* manifest's target, else the bound ``clickhouse`` row, the user connections
    and the built-in defaults (the password is the SecretRef they declare, never a value)."""
    if infra is not None:
        return clickhouse_target(infra)
    from mas.lab.connections import declared_password, resolve_clickhouse_conn

    conn = resolve_clickhouse_conn()
    return ClickHouseTarget(
        host=conn["host"],
        port=conn["port"],
        database=conn["database"],
        user=conn["user"],
        password=declared_password("clickhouse") or None,
        uri=conn["uri"],
    )


def _targets(manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    spec = manifest.get("spec") or manifest
    targets = spec.get("targets")
    if isinstance(targets, list):
        return targets
    # Allow a single-target shorthand: spec: {kind: OtelCollector, endpoint: ...}
    if spec.get("kind"):
        return [spec]
    return []


def otel_collector_target(
    manifest: str | Path | Dict[str, Any],
    *,
    name: Optional[str] = None,
) -> OtelCollectorTarget:
    """Resolve the ``OtelCollector`` target from an infra manifest.

    Args:
        manifest: Path to a ``kind: Infra`` YAML/JSON file, or the parsed dict.
        name: If several OtelCollector targets exist, pick the one whose
            ``name`` matches; otherwise the first is used.

    Raises:
        ValueError: when no ``OtelCollector`` target is present.
    """
    doc = load_checked_document(manifest)
    candidates = [
        t
        for t in _targets(doc)
        if str(t.get("kind")) == OTEL_COLLECTOR_KIND and (name is None or t.get("name") == name)
    ]
    if not candidates:
        raise ValueError(f"no {OTEL_COLLECTOR_KIND!r} target in infra manifest" + (f" (name={name!r})" if name else ""))
    t = candidates[0]
    return OtelCollectorTarget(
        endpoint=str(t.get("endpoint") or ""),
        protocol=str(t.get("protocol") or "otlp-http"),
        service_name=str(t.get("service_name") or ""),
        app_name=str(t.get("app_name") or ""),
    )


def clickhouse_target(
    manifest: str | Path | Dict[str, Any],
    *,
    name: Optional[str] = None,
) -> ClickHouseTarget:
    """Resolve the ``ClickHouse`` target from an infra manifest."""
    doc = load_checked_document(manifest)
    candidates = [
        t for t in _targets(doc) if str(t.get("kind")) == CLICKHOUSE_KIND and (name is None or t.get("name") == name)
    ]
    if not candidates:
        raise ValueError(f"no {CLICKHOUSE_KIND!r} target in infra manifest" + (f" (name={name!r})" if name else ""))
    t = candidates[0]
    return ClickHouseTarget(
        host=str(t.get("host") or ""),
        port=int(t.get("port") or 0),
        database=str(t.get("database") or ""),
        user=str(t.get("user") or ""),
        password=t.get("password") or None,
        table=str(t.get("table") or "otel_traces"),
        uri=str(t.get("uri") or ""),
    )


__all__ = [
    "OtelCollectorTarget",
    "ClickHouseTarget",
    "otel_collector_target",
    "clickhouse_target",
    "resolve_otel_collector",
    "resolve_clickhouse",
    "OTEL_COLLECTOR_KIND",
    "CLICKHOUSE_KIND",
]
