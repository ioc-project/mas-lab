#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Infra manifest — *where* a KG serializes.

An **infra manifest** declares the serialization targets a run can push to. This
library owns the ``Neo4j`` target kind (the KG counterpart of the
``OtelCollector`` target that ``library-telemetry`` owns): it tells
``neo4j_push`` / ``neo4j_dump`` steps which graph database to use.

Manifest shape (``kind: Infra``)::

    apiVersion: mas/v1
    kind: Infra
    metadata:
      name: local-neo4j
    spec:
      targets:
        - kind: Neo4j
          uri: bolt://localhost:7687
          database: neo4j
          username: neo4j
          password: {secret: neo4j}             # SecretRef — never a value

Resolution precedence for connection fields: explicit call arg → this manifest →
the ``neo4j`` row of the bound ``kind: Datastore`` infra → the user connections →
the ``NEO4J_URI`` / ``NEO4J_USER`` / ``NEO4J_DB_AGENT`` settings (the shell, read once by the
command line) → the built-in default. This module reads no environment variable itself. The
password is a SecretRef; the value lives in the secret store (``mas-ctl secrets
set neo4j``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from mas.runtime import settings
from mas.runtime.secrets import current_resolver, load_checked_document
from mas.runtime.secrets.ref import parse_secret_ref_optional

NEO4J_KIND = "Neo4j"


@dataclass(frozen=True)
class Neo4jTarget:
    """A resolved Neo4j serialization target."""

    uri: str = ""
    database: str = ""
    username: str = ""
    password: object = None

    def resolved_uri(self, override: Optional[str] = None) -> str:
        return override or self.uri or settings.get("NEO4J_URI") or "bolt://localhost:7687"

    def resolved_username(self, override: Optional[str] = None) -> str:
        return override or self.username or settings.get("NEO4J_USER") or "neo4j"

    def resolved_database(self, override: Optional[str] = None) -> str:
        return override or self.database or settings.get("NEO4J_DB_AGENT") or "neo4j"

    def password_value(self) -> str:
        """The declared password (a SecretRef, required unless optional), or ``""``."""
        ref = parse_secret_ref_optional(self.password, field="password")
        return (current_resolver().reveal_or_none(ref) or "") if ref else ""


def _check_uri(uri: Optional[str]) -> None:
    from mas.runtime.secrets.url import check_url_has_no_credentials

    if uri:
        check_url_has_no_credentials(uri, field="uri")


def _targets(manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    spec = manifest.get("spec") or manifest
    targets = spec.get("targets")
    if isinstance(targets, list):
        return targets
    if spec.get("kind"):
        return [spec]
    return []


def resolve_neo4j(
    infra: str | Path | Dict[str, Any] | None = None,
    *,
    uri: Optional[str] = None,
) -> Neo4jTarget:
    """Resolve Neo4j the same way a live push would.

    Precedence: *uri*, *infra* manifest, bound ``neo4j`` Datastore row, user connections, default.
    """
    _check_uri(uri)
    conn = resolve_neo4j_conn(infra=infra, uri=uri)
    return Neo4jTarget(
        uri=conn["uri"],
        database=conn["database"],
        username=conn["username"],
        password=conn["password"],
    )


def neo4j_target(
    manifest: str | Path | Dict[str, Any],
    *,
    name: Optional[str] = None,
) -> Neo4jTarget:
    """Resolve the ``Neo4j`` target from an infra manifest.

    Raises:
        ValueError: when no ``Neo4j`` target is present.
    """
    doc = load_checked_document(manifest)
    candidates = [
        t
        for t in _targets(doc)
        if str(t.get("kind")) == NEO4J_KIND and (name is None or t.get("name") == name)
    ]
    if not candidates:
        raise ValueError(
            f"no {NEO4J_KIND!r} target in infra manifest" + (f" (name={name!r})" if name else "")
        )
    t = candidates[0]
    return Neo4jTarget(
        uri=str(t.get("uri") or ""),
        database=str(t.get("database") or ""),
        username=str(t.get("username") or ""),
        password=t.get("password") or None,
    )


def resolve_neo4j_conn(
    *,
    infra: str | Path | Dict[str, Any] | None = None,
    uri: Optional[str] = None,
    username: Optional[str] = None,
    password: object = None,
    database: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve one connection, field by field: explicit value → *infra* manifest → bound ``neo4j``
    Datastore row → user connections → built-in default.

    Shared by ``lab_cli.py``'s ``neo4j-push``/``neo4j-dump`` commands and ``bench.py``'s
    ``Neo4jPushStep``/``Neo4jDumpStep``. ``password`` is a SecretRef object, never a literal; the
    returned one is the explicit one, else the manifest's, else the bound row's or the connections'
    (``None`` when none is declared).
    """
    from mas.lab.connections import declared_password
    from mas.lab.connections import resolve_neo4j_conn as _lab_conn

    _check_uri(uri)
    target = neo4j_target(infra) if infra else Neo4jTarget()
    lab = _lab_conn(
        uri=uri or target.uri or None,
        user=username or target.username or None,
        database=database or target.database or None,
    )
    return {
        "uri": lab["uri"],
        "username": lab["user"],
        "password": password or target.password or declared_password("neo4j") or None,
        "database": lab["database"],
    }


__all__ = [
    "Neo4jTarget",
    "neo4j_target",
    "resolve_neo4j",
    "resolve_neo4j_conn",
    "NEO4J_KIND",
]
