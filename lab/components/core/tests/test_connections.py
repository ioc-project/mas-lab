#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Lab connection helpers take a ctl-bound mapping. They do not read the host file."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.workspace.config import bind_infra_refs
from mas.lab.connections import (
    bind_user_connections,
    reset_user_connections,
    resolve_clickhouse_conn,
    resolve_clickhouse_password,
    resolve_neo4j_conn,
    resolve_neo4j_password,
    resolve_otel_endpoint,
)
from mas.runtime import settings
from mas.runtime.secrets import SecretRefError
from secret_fakes import bound_secrets


def test_clickhouse_uses_bound_connections_not_a_host_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "mas").mkdir()
    (tmp_path / "mas" / "connections.yaml").write_text(
        "connections:\n  clickhouse:\n    host: from-file.example\n    password: {secret: clickhouse}\n",
        encoding="utf-8",
    )
    with bound_secrets({}):
        unbound = resolve_clickhouse_conn()
        assert (unbound["host"], unbound["uri"]) == ("localhost", "")  # the host file is not read
        assert resolve_clickhouse_password() == ""
    entry = {"host": "bound.example", "uri": "https://bound.example:8443", "password": {"secret": "clickhouse"}}
    token = _bound("clickhouse", entry)
    try:
        with bound_secrets({"clickhouse": "pw"}):
            conn = resolve_clickhouse_conn()
            assert (conn["host"], conn["uri"]) == ("bound.example", "https://bound.example:8443")
            assert resolve_clickhouse_password() == "pw"
    finally:
        reset_user_connections(token)


def _bound(name: str, entry: dict):
    return bind_user_connections({"connections": {name: entry}})


def test_nothing_declared_means_no_password_even_for_a_local_server() -> None:
    # kills: an implicit default secret sent to a server that declared none
    with bound_secrets({"clickhouse": "ch", "neo4j": "n4"}):
        assert resolve_clickhouse_password() == ""
        assert "password" not in resolve_clickhouse_conn() and "password" not in resolve_neo4j_conn()


@pytest.mark.parametrize(
    ("password", "secrets", "expected"),
    [
        ({"secret": "ch-pass"}, {"ch-pass": "ch"}, "ch"),
        ({"secret": {"name": "ch-pass", "optional": True}}, {}, ""),
        ("", {"ch-pass": "ch"}, ""),
    ],
)
def test_a_declared_password(password: object, secrets: dict, expected: str) -> None:
    with bound_secrets(secrets):
        token = _bound("clickhouse", {"host": "ch.example", "password": password})
        try:
            assert resolve_clickhouse_password() == expected
        finally:
            reset_user_connections(token)


def test_a_literal_password_raises_without_its_value() -> None:
    with bound_secrets({}):
        token = _bound("clickhouse", {"password": "S3CR3T-literal"})
        try:
            with pytest.raises(SecretRefError) as caught:
                resolve_clickhouse_password()
            assert "S3CR3T-literal" not in str(caught.value)
        finally:
            reset_user_connections(token)


def _row_file(tmp_path: Path, stores: str) -> str:
    path = tmp_path / "stores.yaml"
    path.write_text(
        f"apiVersion: infra/v1\nkind: Datastore\nmetadata: {{name: s}}\nspec:\n  stores:\n{stores}", encoding="utf-8"
    )
    return str(path)


def test_clickhouse_order_is_flag_then_bound_row_then_connections_then_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row_file(tmp_path, "    clickhouse: {host: row.example, port: 9000, password: {secret: ch-row}}\n")
    assert resolve_clickhouse_conn()["host"] == "localhost"  # default
    with settings.using({"CLICKHOUSE_HOST": "from-shell", "CLICKHOUSE_PORT": "9440"}):  # last fallback
        assert (resolve_clickhouse_conn()["host"], resolve_clickhouse_conn()["port"]) == ("from-shell", 9440)
    token = _bound("clickhouse", {"host": "conn.example", "user": "conn", "password": {"secret": "ch-conn"}})
    try:
        with bound_secrets({"ch-row": "row-pw", "ch-conn": "conn-pw"}):
            assert resolve_clickhouse_conn()["host"] == "conn.example"  # connections over the default
            assert resolve_clickhouse_password() == "conn-pw"
            with bind_infra_refs([row]):
                conn = resolve_clickhouse_conn()
                assert (conn["host"], conn["port"], conn["user"]) == ("row.example", 9000, "conn")
                assert resolve_clickhouse_password() == "row-pw"  # a SecretRef revealed at the call
                assert resolve_clickhouse_conn(host="flag.example", port=1)["host"] == "flag.example"
                assert resolve_clickhouse_conn(port=1)["port"] == 1
    finally:
        reset_user_connections(token)


def test_neo4j_order_is_flag_then_bound_row_then_connections_then_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row_file(tmp_path, "    neo4j: {uri: 'bolt://row:7687', password: {secret: n4}}\n")
    assert resolve_neo4j_conn()["uri"] == "bolt://localhost:7687"
    with settings.using({"NEO4J_URI": "bolt://from-shell:7687"}):  # last fallback
        assert resolve_neo4j_conn()["uri"] == "bolt://from-shell:7687"
    token = _bound("neo4j", {"uri": "bolt://conn:7687", "user": "conn", "database": "conndb"})
    try:
        assert resolve_neo4j_conn()["uri"] == "bolt://conn:7687"
        with bind_infra_refs([row]), bound_secrets({"n4": "pw"}):
            conn = resolve_neo4j_conn()
            assert (conn["uri"], conn["user"], conn["database"]) == ("bolt://row:7687", "conn", "conndb")
            assert resolve_neo4j_conn(uri="bolt://flag:7687")["uri"] == "bolt://flag:7687"
            assert resolve_neo4j_password() == "pw"
    finally:
        reset_user_connections(token)


def test_otel_endpoint_order_is_flag_then_bound_row_then_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row_file(tmp_path, "    otel: {endpoint: 'http://row:4318'}\n")
    assert resolve_otel_endpoint() == ""
    with settings.using({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://from-shell:4318"}):  # last fallback
        assert resolve_otel_endpoint() == "http://from-shell:4318"
    token = _bound("otel", {"endpoint": "http://conn:4318"})
    try:
        assert resolve_otel_endpoint() == "http://conn:4318"
        with bind_infra_refs([row]):
            assert resolve_otel_endpoint() == "http://row:4318"
            assert resolve_otel_endpoint("http://flag:4318") == "http://flag:4318"
    finally:
        reset_user_connections(token)
