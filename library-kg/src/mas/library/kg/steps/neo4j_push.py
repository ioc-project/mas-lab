#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Standalone step: push kg.jsonld to Neo4j."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from mas.runtime.secrets import current_resolver
from mas.runtime.secrets.ref import parse_secret_ref_optional

from mas.library.kg.artifact import KGArtifact

logger = logging.getLogger(__name__)


def _resolve_conn(
    uri: Optional[str],
    username: Optional[str],
    password: object,
    database: Optional[str],
    *,
    reveal: bool = True,
) -> Dict[str, str]:
    """Resolve Neo4j connection params: explicit value, else the bound Datastore row, the
    connections, the defaults.

    The password is a SecretRef (explicit, else the one the row or the connections declare); it is
    revealed here, at the call that connects, and only when *reveal*.
    """
    from mas.lab.connections import declared_password, resolve_neo4j_conn

    lab = resolve_neo4j_conn(uri=uri, user=username, database=database)
    raw = password or declared_password("neo4j")
    ref = parse_secret_ref_optional(raw, field="password") if reveal else None
    return {
        "uri": lab["uri"],
        "username": lab["user"],
        "password": (current_resolver().reveal_or_none(ref) or "") if ref else "",
        "database": lab["database"],
    }


def run_neo4j_push(
    artifact: Union[KGArtifact, str, Path],
    *,
    uri: Optional[str] = None,
    username: Optional[str] = None,
    password: object = None,
    database: Optional[str] = None,
    batch_size: int = 200,
    app_name: str = "",
    source: str = "mas-lab",
    annotations: Optional[Dict[str, Any]] = None,
    extension_layers: Optional[List[str]] = None,
    clear_session: bool = False,
    ensure_indexes: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Push a KG to Neo4j.

    Connection params fall back to the ``neo4j`` row of the bound ``Datastore``
    infra, then the user connections, then the built-in defaults. The password
    is a SecretRef (required unless optional); none declared means no password.

    Args:
        artifact: Input KG. Accepts a KGArtifact, a path string, or a Path
            object.
        uri: Bolt URI.
        username: Neo4j username.
        password: SecretRef for the password (none: no password).
        database: Target database name.
        batch_size: UNWIND batch size.
        app_name: Written as ``appName`` on every element.
        source: Data-origin marker.
        annotations: Extra attributes merged onto every element.
        extension_layers: Optional enabled extension layers (for example:
            ``["experiment"]``).
        clear_session: Delete existing nodes for this session before pushing.
        ensure_indexes: Create covering indexes before writing.
        dry_run: Build Cypher but do NOT connect to Neo4j.

    Returns:
        Summary dict: ``{"rows", "nodes", "edges", "uri", ...}``
    """
    from mas.library.kg.neo4j.push import push_kg_to_neo4j

    input_was_path = not isinstance(artifact, KGArtifact)
    input_path_obj = Path(artifact).expanduser().resolve() if input_was_path else None

    kg = KGArtifact.coerce(artifact)

    conn = _resolve_conn(uri, username, password, database, reveal=not dry_run)
    logger.info(
        "neo4j_push: %s → %s  db=%s  dry_run=%s",
        input_path_obj if input_path_obj else repr(artifact),
        conn["uri"],
        conn["database"],
        dry_run,
    )

    result = push_kg_to_neo4j(
        kg.to_doc(),
        uri=conn["uri"],
        username=conn["username"],
        password=conn["password"],
        database=conn["database"],
        batch_size=batch_size,
        app_name=app_name,
        source=source,
        annotations=annotations,
        extension_layers=extension_layers,
        clear_session=clear_session,
        ensure_indexes=ensure_indexes,
        dry_run=dry_run,
    )

    result["dry_run"] = bool(dry_run)
    if "nodes" in result and "node_count" not in result:
        result["node_count"] = int(result["nodes"])
    if "edges" in result and "edge_count" not in result:
        result["edge_count"] = int(result["edges"])

    if input_was_path:
        result["kg_path"] = str(input_path_obj)

    return result
