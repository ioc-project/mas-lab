#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The execute sandbox is a runtime fact: a ``Sandbox`` infra row bound to agents by the Flavour, never an Agent key."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.bind import BindError, bind_flavour
from mas.ctl.validate import validate_data, validate_file

ROW = {
    "apiVersion": "infra/v1",
    "kind": "Sandbox",
    "metadata": {"name": "jail"},
    "spec": {
        "plugin": "confined",
        "root": "./sandbox",
        "params": {"timeout_s": 5, "max_memory_bytes": 1 << 30, "deny_network": True, "deny_read": ["~/.ssh"]},
    },
}


def _row(**spec) -> dict:
    return {**ROW, "spec": spec}


def _flavour(bind: dict) -> dict:
    return {"apiVersion": "mas/v1", "kind": "Flavour", "metadata": {"name": "prod"}, "spec": {"bind": bind}}


def _ok(doc: dict, kind: str, tmp_path: Path) -> bool:
    path = tmp_path / f"{kind}.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return validate_file(path, kind=kind, strict=True).ok


def test_a_sandbox_row_validates(tmp_path) -> None:
    assert _ok(ROW, "infra", tmp_path)


@pytest.mark.parametrize(
    "params",
    [
        {"deny_netwrk": True},  # a typo
        {"timeout_s": 0},
        {"timeout_s": "5"},
        {"deny_network": "yes"},
        {"deny_read": "~/.ssh"},
        {"deny_read": [""]},
        {"max_memory_bytes": 0},
    ],
)
def test_an_option_confined_does_not_take_or_takes_wrongly_is_refused(params, tmp_path) -> None:
    # kills: a typo in a sandbox row passing validation and the sandbox running without the limit
    assert not _ok(_row(plugin="confined", params=params), "infra", tmp_path)


def test_workdir_takes_no_options_and_a_policy_names_a_type_and_a_file(tmp_path) -> None:
    assert _ok(_row(plugin="workdir"), "infra", tmp_path)
    assert not _ok(_row(plugin="workdir", params={"deny_network": True}), "infra", tmp_path)
    srt = _row(plugin="confined", policy={"type": "srt", "ref": "policy.json"})
    assert not _ok(srt, "infra", tmp_path)  # the file must exist: a typo in the path is found by validate
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    assert _ok(srt, "infra", tmp_path)
    assert not _ok(_row(plugin="confined", policy={"type": "srt"}), "infra", tmp_path)
    assert not _ok(_row(plugin="confined", policy={"ref": "policy.json"}), "infra", tmp_path)


def test_the_agent_no_longer_has_the_key(tmp_path) -> None:
    # kills: the sandbox policy coming back as a key of the logic spec, which names no runtime fact
    agent = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "test"},
        "spec": {"description": "test agent", "execute_sandbox": {"plugin": "workdir"}},
    }
    assert not validate_data(agent, kind="agent").ok


def test_a_flavour_binds_a_sandbox_to_every_agent_or_to_one(tmp_path) -> None:
    assert _ok(_flavour({"sandbox": "jail"}), "flavour", tmp_path)
    assert _ok(_flavour({"agents": {"desk": {"sandbox": "jail"}}}), "flavour", tmp_path)
    assert not _ok(_flavour({"sandbox": 3}), "flavour", tmp_path)


def test_bind_gives_each_agent_its_row_and_the_agent_entry_wins() -> None:
    resolved = ResolvedInfra(sandboxes={"jail": {"plugin": "workdir"}, "tight": {"plugin": "confined"}})
    flavour = {"bind": {"sandbox": "jail", "agents": {"ops": {"sandbox": "tight"}}}}
    bound = bind_flavour(resolved, flavour, agent_ids=["desk", "ops"])
    assert bound.agent_sandbox == {"desk": "jail", "ops": "tight"}
    assert bind_flavour(resolved, {"bind": {}}, agent_ids=["desk"]).agent_sandbox == {}


def test_bind_refuses_a_name_that_is_no_sandbox_row() -> None:
    # kills: a typo in bind.sandbox leaving the agent's tool bodies unsandboxed without a word
    resolved = ResolvedInfra(sandboxes={"jail": {"plugin": "workdir"}})
    with pytest.raises(BindError, match="no Sandbox row"):
        bind_flavour(resolved, {"bind": {"sandbox": "jial"}}, agent_ids=["desk"])
    with pytest.raises(BindError, match="no Sandbox row"):
        bind_flavour(resolved, {"bind": {"agents": {"desk": {"sandbox": "jial"}}}}, agent_ids=["desk"])


def test_a_key_the_runtime_does_not_read_is_refused_by_the_schema(tmp_path) -> None:
    # kills: the schema accepting a sandbox row key that parse_sandbox_row refuses when the session starts
    assert not _ok(_row(plugin="confined", rooot="./x"), "infra", tmp_path)
    assert not _ok(_row(plugin="confined", policy={"type": "native", "ref": "p.yaml", "extra": 1}), "infra", tmp_path)


def test_the_row_keys_of_the_runtime_are_those_of_the_schema() -> None:
    from mas.runtime.contracts.sandbox import _POLICY_KEYS, _ROW_KEYS

    path = Path(__file__).resolve().parents[2] / "docs/schemas/runtime/fragments/infra-sandbox.schema.yaml"
    schema = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert _ROW_KEYS == frozenset(schema["properties"])
    assert _POLICY_KEYS == frozenset(schema["properties"]["policy"]["properties"])
