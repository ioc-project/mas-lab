#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``runtime:`` and ``infra:`` written inline in config.yaml, and their override paths."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs, resolve_runtime_engine
from mas.ctl.validate import validate_data
from mas.ctl.workspace.config import WorkspaceConfig
from mas.runtime.secrets.errors import SecretRefError

_RUNTIME = (
    "apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata: {{name: r}}\nspec:\n  isolation: {iso}\n  stream: {stream}\n"
)
_STORES = "apiVersion: infra/v1\nkind: Datastore\nmetadata: {name: s}\nspec:\n  stores:\n    neo4j: {uri: 'bolt://file:7687'}\n"


def _ws(tmp_path: Path, config: str) -> WorkspaceConfig:
    (tmp_path / "config.yaml").write_text(config)
    return WorkspaceConfig.load(tmp_path)


def test_config_without_the_keys_is_unchanged(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "mas_ctl: {flavour: local}\n")
    assert ws.inline_runtime == {} and ws.inline_infra == {}
    assert resolve_runtime_engine(anchor=tmp_path, workspace=ws) == {}
    assert resolve_infra_refs(["standard:openai"], anchor=tmp_path, workspace=ws).stores == {}


def test_schema_accepts_and_refuses() -> None:
    ok = {"runtime": {"isolation": "process"}, "infra": {"stores": {"neo4j": {"uri": "bolt://h:7687"}}}}
    assert validate_data(ok, kind="config").ok
    assert not validate_data({"runtime": {"isolation": "fork"}}, kind="config").ok
    assert not validate_data({"runtime": {"bogus": 1}}, kind="config").ok
    assert not validate_data({"infra": {"stores": {"neo4j": {"port": "x"}}}}, kind="config").ok


def test_bad_inline_block_raises(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "runtime: {isolation: fork}\n")
    with pytest.raises(ValueError, match="not one of"):
        resolve_runtime_engine(anchor=tmp_path, workspace=ws)


def test_inline_runtime_is_after_files_and_before_cli(tmp_path: Path) -> None:
    (tmp_path / "file.yaml").write_text(_RUNTIME.format(iso="thread", stream="true"))
    (tmp_path / "cli.yaml").write_text(
        "apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata: {name: c}\nspec: {stream: false}\n"
    )
    ws = _ws(tmp_path, "runtime_refs: [file.yaml]\nruntime: {isolation: process}\n")
    assert resolve_runtime_engine(anchor=tmp_path, workspace=ws) == {"isolation": "process", "stream": True}
    merged = resolve_runtime_engine(["cli.yaml"], anchor=tmp_path, workspace=ws)
    assert merged == {"isolation": "process", "stream": False}
    assert (
        resolve_infra_refs(["standard:openai"], anchor=tmp_path, workspace=ws).runtime_engine["isolation"] == "process"
    )


def test_inline_infra_wins_over_infra_ref_files(tmp_path: Path) -> None:
    (tmp_path / "stores.yaml").write_text(_STORES)
    ws = _ws(tmp_path, "infra_refs: [stores.yaml]\ninfra:\n  stores:\n    neo4j: {uri: 'bolt://inline:7687'}\n")
    assert resolve_infra_refs([], anchor=tmp_path, workspace=ws).stores["neo4j"]["uri"] == "bolt://inline:7687"
    # a CLI ref replaces the file refs; the inline block stays, under the CLI refs
    cli = resolve_infra_refs(["stores.yaml"], anchor=tmp_path, workspace=ws)
    assert cli.stores["neo4j"]["uri"] == "bolt://file:7687"


def test_inline_infra_secret_stays_a_ref_and_literals_are_refused(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "infra:\n  stores:\n    neo4j: {uri: 'bolt://h:7687', password: {secret: neo}}\n")
    row = resolve_infra_refs([], anchor=tmp_path, workspace=ws).stores["neo4j"]
    assert str(row["password"]) == "secret:neo/value"
    with pytest.raises(SecretRefError, match="credentials"):  # refused when config.yaml is read
        _ws(tmp_path, "infra:\n  stores:\n    neo4j: {uri: 'bolt://u:pw@h:7687'}\n")


def test_inline_infra_refuses_file_only_keys(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "infra:\n  includes: [standard:openai]\n")
    with pytest.raises(InfraResolveError, match="includes"):
        resolve_infra_refs([], anchor=tmp_path, workspace=ws)


@pytest.mark.parametrize("root", ["workspace", "config"])
def test_override_paths_reach_the_inline_blocks(tmp_path: Path, root: str) -> None:
    ws = _ws(tmp_path, "runtime: {isolation: thread}\ninfra:\n  stores:\n    neo4j: {uri: 'bolt://a:1'}\n")
    patched = ws.with_cli_overrides([f"{root}:runtime.isolation=process", f"{root}:infra.stores.neo4j.uri=bolt://b:2"])
    assert resolve_runtime_engine(anchor=tmp_path, workspace=patched) == {"isolation": "process"}
    assert resolve_infra_refs([], anchor=tmp_path, workspace=patched).stores["neo4j"]["uri"] == "bolt://b:2"
    with pytest.raises(ValueError, match="not in the schema"):
        ws.with_cli_overrides([f"{root}:runtime.bogus=1"])
