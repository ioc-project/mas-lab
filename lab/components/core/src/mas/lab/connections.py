#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Connection resolution for lab codecs: the spec first, passwords as SecretRef.

The stable configuration is a ``kind: Datastore`` infra row (committed, no secrets)::

    apiVersion: infra/v1
    kind: Datastore
    metadata: {name: stores}
    spec:
      stores:
        neo4j:
          uri: bolt://localhost:7687
          user: neo4j
          database: neo4j
          password: {secret: neo4j}

The password is a SecretRef; the value lives in the secret store
(``mas-ctl secrets set neo4j`` / ``mas-ctl secrets set clickhouse``).

Resolution order for each field (highest to lowest priority):
  1. **Explicit value**   a step parameter or a CLI flag
  2. **Run setting**      ``NEO4J_URI`` / ``NEO4J_USER`` / ``NEO4J_DB_AGENT``, ``CLICKHOUSE_HOST`` / ``_PORT`` /
                          ``_USER`` / ``_DATABASE`` and ``OTEL_EXPORTER_OTLP_ENDPOINT``, as the command line read
                          them from the shell (``mas.runtime.settings``): the last-minute override
  3. **Bound Datastore row** ``stores.neo4j`` / ``stores.clickhouse`` / ``stores.otel`` of the bound infra
  4. **User connections**  ctl loads ``$XDG_CONFIG_HOME/mas/connections.yaml`` and binds it
  5. **Built-in default**  ``bolt://localhost:7687``, ``localhost:8123``, ...

A step's own ``infra:`` target file sits between 1 and 2 as well; the step resolvers of the telemetry and
KG libraries handle it before they call these functions. No environment variable is read here: the shell's
values reach this code only through the run settings.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Dict, Mapping, Optional

from mas.runtime import hostenv, settings

_USER_CONNECTIONS: ContextVar[Mapping[str, Any] | None] = ContextVar("mas_lab_user_connections", default=None)


def bind_user_connections(data: Mapping[str, Any] | None) -> Token[Mapping[str, Any] | None]:
    """Hand the ctl-loaded connections file to lab resolvers. Lab never reads the host file."""
    return _USER_CONNECTIONS.set(dict(data or {}))


def reset_user_connections(token: Token[Mapping[str, Any] | None]) -> None:
    _USER_CONNECTIONS.reset(token)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _resolve_value(v: Any) -> str:
    """Resolve a single config value. Secrets are SecretRef objects; hosts are plain strings.

    A missing optional secret resolves to ``""``; a missing required one raises.
    """
    from mas.runtime.secrets import SecretRefError, current_resolver
    from mas.runtime.secrets.ref import is_ref, parse_secret_ref

    if isinstance(v, str) and v.startswith("env:"):
        raise SecretRefError(
            "env: prefix is removed; write a SecretRef ({secret: NAME}) for a secret, "
            "or a plain overlay value for a host"
        )
    if is_ref(v):
        return current_resolver().reveal_or_none(parse_secret_ref(v)) or ""
    return str(v) if v is not None else ""


def _load_named_connection(name: str) -> Dict[str, Any]:
    """Return the raw config entry for *name* from the mapping ctl bound.

    Empty when nothing is bound or the entry is absent. Lab never opens the host file.
    """
    raw = _USER_CONNECTIONS.get() or {}
    block = raw.get("connections") if isinstance(raw.get("connections"), dict) else raw
    entry = (block or {}).get(name) if isinstance(block, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def bound_row(name: str) -> Dict[str, Any]:
    """The bound ``Datastore`` row *name* (``{}`` when no infra is bound or the row is absent)."""
    from mas.ctl.infra.lab_rows import bound_store

    return bound_store(name) or {}


def declared_password(name: str) -> Any:
    """The raw password (a SecretRef, never a value) the bound row, else the user connections, declare."""
    row = bound_row(name)
    return row["password"] if row.get("password") not in (None, "") else _load_named_connection(name).get("password")


def _pick(key: str, flag: Any, rows: list[Mapping[str, Any]], default: Any) -> Any:
    """*flag* if given, else the first row holding *key*, else *default*."""
    if flag is not None:
        return flag
    for row in rows:
        if key in row:
            resolved = _resolve_value(row[key])
            if resolved:
                return resolved
    return default


def _from_settings(**names: str) -> Dict[str, Any]:
    """A row of the run settings: ``{field: value}`` for each ``field=SETTING_NAME`` that is set."""
    return {key: value for key, name in names.items() if (value := settings.get(name).strip())}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_clickhouse_conn(
    *,
    host: Optional[str] = None,
    port: Optional[int] = None,
    user: Optional[str] = None,
    database: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the ClickHouse HTTP connection data, without a password.

    Resolution order per field:
        explicit value > ``CLICKHOUSE_*`` setting (command-line override) > bound ``clickhouse`` Datastore row
        > user connections > built-in default

    Nothing here touches the secret store: a caller that authenticates asks
    :func:`resolve_clickhouse_password` for the password when it connects.

    ``uri`` (``https://...`` for TLS) comes from the row or the user connections only.

    Returns:
        Dict with keys: ``host``, ``port`` (int), ``user``, ``database``, ``uri``.
    """
    rows = [
        _from_settings(
            host="CLICKHOUSE_HOST", port="CLICKHOUSE_PORT", user="CLICKHOUSE_USER", database="CLICKHOUSE_DATABASE"
        ),
        bound_row("clickhouse"),
        _load_named_connection("clickhouse"),
    ]
    try:
        resolved_port = int(_pick("port", port, rows, 8123))
    except (TypeError, ValueError):
        resolved_port = 8123
    return {
        "host": _pick("host", host, rows, "localhost"),
        "port": resolved_port,
        "user": _pick("user", user, rows, "admin"),
        "database": _pick("database", database, rows, "default"),
        "uri": _pick("uri", None, rows, ""),
    }


def reveal_password(raw: Any) -> str:
    """The declared password (a SecretRef, required unless optional), ``""`` when none is declared."""
    from mas.runtime.secrets import current_resolver
    from mas.runtime.secrets.ref import parse_secret_ref_optional

    ref = parse_secret_ref_optional(raw, field="password")
    return (current_resolver().reveal_or_none(ref) or "") if ref else ""


def resolve_clickhouse_password() -> str:
    """Reveal the ClickHouse password the bound row or the user connections declare, at the call that connects."""
    return reveal_password(declared_password("clickhouse"))


def resolve_neo4j_password() -> str:
    """Reveal the Neo4j password the bound row or the user connections declare, at the call that connects."""
    return reveal_password(declared_password("neo4j"))


def resolve_neo4j_conn(
    *,
    uri: Optional[str] = None,
    user: Optional[str] = None,
    database: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the Neo4j Bolt connection data, without a password.

    Resolution order per field:
        explicit value > ``NEO4J_*`` setting (command-line override) > bound ``neo4j`` Datastore row > user connections
        > built-in default

    Nothing here touches the secret store: see :func:`resolve_neo4j_password`.

    Returns:
        Dict with keys: ``uri``, ``user``, ``database``.
    """
    rows = [
        _from_settings(uri="NEO4J_URI", user="NEO4J_USER", database="NEO4J_DB_AGENT"),
        bound_row("neo4j"),
        _load_named_connection("neo4j"),
    ]
    return {
        "uri": _pick("uri", uri, rows, "bolt://localhost:7687"),
        "user": _pick("user", user, rows, "neo4j"),
        "database": _pick("database", database, rows, "neo4j"),
    }


def resolve_otel_endpoint(endpoint: Optional[str] = None) -> str:
    """The OTLP collector endpoint.

    Explicit value > ``OTEL_EXPORTER_OTLP_ENDPOINT`` setting (command-line override) > bound ``otel`` row >
    user connections, else ``""``."""
    rows = [_from_settings(endpoint="OTEL_EXPORTER_OTLP_ENDPOINT"), bound_row("otel"), _load_named_connection("otel")]
    return str(_pick("endpoint", endpoint, rows, ""))


def ensure_service_running(
    service_name: str,
    *,
    profile: str = "prod",
    mas_lab_url: Optional[str] = None,
    timeout: int = 60,
) -> None:
    """Ensure a workspace service is running via the mas-lab REST API.

    Calls ``POST /api/services/start`` on the running ``mas-lab serve`` instance,
    then polls the job until it completes.  Used to start kubectl port-forwards
    (profile ``prod``) or Docker Compose services (profile ``local``) before
    establishing a downstream connection.

    Args:
        service_name: Name matching ``config/services/<name>.yaml``.
        profile:      ``'prod'`` (kubectl port-forward) or ``'local'`` (Docker).
        mas_lab_url:  Base URL of the mas-lab server.  Defaults to the
                      ``MAS_LAB_URL`` environment variable, then
                      ``http://localhost:8090``.
        timeout:      Seconds to wait for the start job to complete.

    Raises:
        RuntimeError: If the API call fails or the job does not complete.
    """
    import json as _json
    import time as _time
    import urllib.error
    import urllib.request

    url = (mas_lab_url or hostenv.get("MAS_LAB_URL") or "http://localhost:8090").rstrip("/")

    body = _json.dumps({"services": [service_name], "profile": profile}).encode()
    req = urllib.request.Request(
        f"{url}/api/services/start",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            result = _json.loads(r.read())
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach mas-lab server at {url}: {exc}\nIs 'mas-lab serve' running?") from exc

    job_id = result.get("job_id")
    if not job_id:
        return  # service may have already been running

    deadline = _time.time() + timeout
    while _time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/jobs/{job_id}", timeout=5) as r:
                job = _json.loads(r.read())
            status = job.get("status", "running")
            if status == "done":
                return
            if status == "error":
                raise RuntimeError(
                    f"Service start failed for {service_name!r} (profile={profile}): {job.get('stderr', '')}"
                )
        except urllib.error.URLError:
            pass
        _time.sleep(1.5)

    raise RuntimeError(
        f"Timed out waiting for service {service_name!r} to start (profile={profile}, timeout={timeout}s)"
    )
