#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What mas-ctl writes into an agent so it can send to a group, and what it refuses."""

from __future__ import annotations

from typing import Any

import pytest
from mas.ctl.manifest.agency_groups import agency_group_findings, expand_agency_groups
from mas.ctl.manifest.mas_agent_merge import compile_agent_spec


def _mas(topology: dict[str, Any] | None = None, workers: int = 3, extra_agent: str = "") -> dict[str, Any]:
    agents = [{"id": "boss", "ref": "./boss.yaml"}, {"id": "worker", "ref": "./worker.yaml", "count": workers}]
    if extra_agent:
        agents.append({"id": extra_agent, "ref": "./other.yaml"})
    spec: dict[str, Any] = {
        "agency": {"agents": agents},
        "topology": topology or {"kind": "star", "params": {"hub": "boss"}},
    }
    return {"apiVersion": "mas/v1", "kind": "MAS", "metadata": {"name": "m"}, "spec": spec}


def _compile(
    agent: str = "boss", spec: dict[str, Any] | None = None, mas: dict[str, Any] | None = None
) -> dict[str, Any]:
    mas = expand_agency_groups(mas or _mas())
    manifest: dict[str, Any] = {"metadata": {"name": agent}, "spec": spec or {}}
    compile_agent_spec(manifest, mas["spec"]["workflow"], agent_id=agent, mas=mas)
    return manifest["spec"]["communication"]


def test_the_hub_can_address_the_groups_whose_members_are_all_its_peers() -> None:
    communication = _compile()
    workers = ["worker-1", "worker-2", "worker-3"]
    assert communication["groups"] == {"worker": workers, "leaves": workers}
    assert "address" not in communication  # no policy declared: `all` applies


def test_a_leaf_that_reaches_nobody_holds_no_group() -> None:
    # a send to a group reaches the members that are the agent's peers: a leaf with none has nothing to list
    communication = _compile(agent="worker-1")
    assert communication["peers"] == [] and "groups" not in communication


def test_an_agent_in_a_group_lists_the_members_it_reaches_not_the_whole_group() -> None:
    declared = {"communication": {"peers": [{"id": "worker-2"}]}}
    communication = _compile(agent="worker-1", spec=declared)
    assert communication["groups"] == {"worker": ["worker-2"], "leaves": ["worker-2"]}


def test_a_group_the_agent_is_outside_of_and_cannot_reach_whole_is_left_out() -> None:
    mas = _mas()
    mas["spec"]["agency"]["groups"] = {"team": ["worker-1", "worker-2"]}
    assert "team" not in _compile(agent="worker-3", mas=mas).get("groups", {})
    assert "team" in _compile(agent="boss", mas=mas)["groups"]


def test_a_policy_the_agent_declares_is_kept_and_checked() -> None:
    declared = {"communication": {"address": {"worker": {"kind": "round_robin", "seed": 3}}}}
    assert _compile(spec=declared)["address"] == {"worker": {"kind": "round_robin", "seed": 3}}


@pytest.mark.parametrize(
    ("policy", "needle"),
    [
        ("sometimes", "not an installed comm_pattern"),
        ({"kind": "round_robin", "seed": "3"}, "seed must be an integer"),
        ({"kind": "round_robin", "params": [1]}, "params must be a mapping"),
        ({"kind": "round_robin", "params": {"k": 2}}, "unknown parameter"),
    ],
)
def test_an_address_policy_that_does_not_fit_is_an_error(policy: Any, needle: str) -> None:
    with pytest.raises(ValueError, match=needle):
        _compile(spec={"communication": {"address": {"worker": policy}}})


def test_a_group_named_like_a_peer_of_the_agent_is_an_error() -> None:
    declared = {"communication": {"peers": [{"id": "worker"}]}}
    with pytest.raises(ValueError, match="same name as the agent or one of its peers"):
        _compile(spec=declared)


def test_a_group_named_like_an_agent_is_an_error_for_validate() -> None:
    assert agency_group_findings(_mas(extra_agent="leaves"))  # the topology publishes `leaves`; an agent has that id
    assert agency_group_findings(_mas(extra_agent="worker"))  # `worker` is the count group


def test_without_the_mas_document_nothing_is_added() -> None:
    manifest: dict[str, Any] = {"metadata": {"name": "boss"}, "spec": {}}
    compile_agent_spec(manifest, {"nodes": [{"id": "boss", "delegates_to": ["w"]}]}, agent_id="boss")
    assert manifest["spec"]["communication"] == {"peers": [{"id": "w"}]}
