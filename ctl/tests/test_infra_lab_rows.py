#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``Datastore`` infra rows: parsing, refusals, merge order and the bound-job accessors."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.infra.lab_rows import bound_store
from mas.ctl.infra.models import InfraManifest
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.workspace.config import bind_infra_refs
from mas.runtime.secrets.ref import SecretRef

_STORES = """\
apiVersion: infra/v1
kind: Datastore
metadata: {name: stores}
spec:
  stores:
    neo4j:
      uri: bolt://localhost:7687
      user: neo4j
      password: {secret: neo4j}
    clickhouse: {host: ch, port: 8123}
    otel: {endpoint: "http://localhost:4318", protocol: http, service_name: lab}
    custom: {anything: 1}
"""


def _write(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _doc(kind: str, spec: str) -> dict:
    import yaml

    return yaml.safe_load(f"apiVersion: infra/v1\nkind: {kind}\nmetadata: {{name: x}}\nspec:\n{spec}")


def test_a_datastore_row_is_parsed() -> None:
    infra = InfraManifest.from_document(
        _doc("Datastore", "  stores:\n    neo4j: {uri: 'bolt://h:1', password: {secret: n}}\n    x: {a: 1}\n")
    )
    assert isinstance(infra.stores["neo4j"]["password"], SecretRef)
    assert infra.stores["x"] == {"a": 1}
    assert infra.to_document()["spec"]["stores"]["neo4j"]["password"] == {"secret": "n"}


@pytest.mark.parametrize(
    "row, message",
    [
        ("neo4j: {uri: 'bolt://u:p@h:1'}", "credentials"),
        ("otel: {endpoint: 'http://u:p@h:4318'}", "credentials"),
        ("neo4j: {password: plain}", "SecretRef"),
        ("clickhouse: {port: '8123'}", "port"),
    ],
)
def test_a_bad_store_row_is_refused(row: str, message: str) -> None:
    with pytest.raises(Exception, match=message):
        InfraManifest.from_document(_doc("Datastore", f"  stores:\n    {row}\n"))


def test_later_rows_win_per_store_and_per_key(tmp_path: Path) -> None:
    a = _write(tmp_path, "a.yaml", _STORES)
    b = _write(
        tmp_path,
        "b.yaml",
        "apiVersion: infra/v1\nkind: Datastore\nmetadata: {name: b}\nspec:\n  stores:\n    neo4j: {uri: 'bolt://other:7687'}\n",
    )
    infra = resolve_infra_refs([a, b], anchor=tmp_path)
    assert infra.stores["neo4j"] == {"uri": "bolt://other:7687"}  # the later row replaces the whole store
    assert infra.stores["clickhouse"]["port"] == 8123


def test_the_accessor_reads_the_bound_refs(tmp_path: Path) -> None:
    assert bound_store("neo4j") is None  # nothing bound
    a = _write(tmp_path, "a.yaml", _STORES)
    with bind_infra_refs([a]):
        assert bound_store("neo4j")["uri"] == "bolt://localhost:7687"
        assert bound_store("nope") is None
