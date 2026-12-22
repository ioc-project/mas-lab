#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.topology``: the hook loads the plugin and writes peers, groups and the entry; errors are clean."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from mas.ctl.compile import compile_manifest
from mas.ctl.infra.identities import workflow_peers
from mas.ctl.manifest.agency_groups import AgencyGroupError, expand_agency_groups, group_members
from mas.ctl.validate import validate_data

AGENT = """apiVersion: mas/v1
kind: Agent
metadata:
  name: {name}
spec:
  description: {name} agent
  models:
    - model: gpt-4o-mini
"""

STAR = {"kind": "star", "params": {"hub": "boss"}}


def _mas(topology: Any, *, workers: int = 3, workflow: dict | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "agency": {
            "agents": [
                {"id": "boss", "ref": "./agents/boss.yaml"},
                {"id": "worker", "ref": "./agents/worker.yaml", "count": workers},
            ]
        }
    }
    if topology is not None:
        spec["topology"] = topology
    if workflow is not None:
        spec["workflow"] = workflow
    return {"apiVersion": "mas/v1", "kind": "MAS", "metadata": {"name": "shaped"}, "spec": spec}


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "agents").mkdir()
    for name in ("boss", "worker"):
        (tmp_path / "agents" / f"{name}.yaml").write_text(AGENT.format(name=name), encoding="utf-8")
    return tmp_path


def _write(folder: Path, name: str, doc: dict[str, Any]) -> Path:
    path = folder / name
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def test_a_star_writes_the_hubs_peers_an_entry_and_its_groups() -> None:
    out = expand_agency_groups(_mas(STAR))
    workers = ["worker-1", "worker-2", "worker-3"]
    assert workflow_peers(out, "boss") == workers
    assert workflow_peers(out, "worker-1") == []
    assert out["spec"]["workflow"]["entry"] == "boss"
    groups = group_members(out)
    assert groups["hub"] == ["boss"] and groups["leaves"] == workers and groups["worker"] == workers


def test_a_manifest_entry_wins_over_the_shapes_default() -> None:
    out = expand_agency_groups(_mas(STAR, workflow={"entry": "worker-1"}))
    assert out["spec"]["workflow"]["entry"] == "worker-1"


def test_a_shape_without_parameters_is_one_line_and_expanding_twice_changes_nothing() -> None:
    once = expand_agency_groups(_mas("ring"))
    assert workflow_peers(once, "boss") == ["worker-1", "worker-3"]
    assert expand_agency_groups(once) == once
    assert "workflow" not in expand_agency_groups(_mas(None))["spec"]


def test_a_written_delegation_stays_a_delegation_and_is_not_repeated_as_a_peer() -> None:
    workflow = {"nodes": [{"id": "boss", "delegates_to": ["worker-2"]}]}
    node = {n["id"]: n for n in expand_agency_groups(_mas(STAR, workflow=workflow))["spec"]["workflow"]["nodes"]}[
        "boss"
    ]
    assert node["delegates_to"] == ["worker-2"]
    assert node["peers"] == ["worker-1", "worker-3"]


@pytest.mark.parametrize(
    ("topology", "needle"),
    [
        ({"kind": "moebius"}, "not an installed topology plugin"),
        ({"kind": "tree"}, "not an installed topology plugin"),
        ({"kind": "star", "params": {"hub": "ghost"}}, "topology hub names 'ghost'"),
        ({"kind": "star", "params": {"hubb": "boss"}}, "unknown parameter"),
        ({"kind": "star", "params": {"directed": "false"}}, "directed must be true or false"),
    ],
)
def test_a_shape_that_does_not_fit_is_an_error_that_says_why(topology: Any, needle: str) -> None:
    with pytest.raises(AgencyGroupError, match=needle):
        expand_agency_groups(_mas(topology))


def test_a_published_group_cannot_take_an_agent_id_or_shadow_an_authored_group() -> None:
    doc = _mas(STAR)
    doc["spec"]["agency"]["agents"].append({"id": "leaves", "ref": "./agents/worker.yaml"})
    with pytest.raises(AgencyGroupError, match="group 'leaves'.*agent 'leaves'"):
        expand_agency_groups(doc)
    doc = _mas(STAR)
    doc["spec"]["agency"]["groups"] = {"leaves": ["worker-1"]}
    with pytest.raises(AgencyGroupError, match="also declared in spec.agency.groups"):
        expand_agency_groups(doc)


def test_validate_reports_a_bad_topology_an_empty_roster_and_a_peer_that_is_nobody(folder: Path) -> None:
    good = validate_data(_mas("ring"), source="m", kind="mas", base_dir=folder)
    assert good.ok, good.issues
    bad = validate_data(_mas({"kind": "star", "params": {"hub": "ghost"}}), source="m", kind="mas", base_dir=folder)
    assert not bad.ok and any("hub names 'ghost'" in i.message for i in bad.issues)
    empty = {"apiVersion": "mas/v1", "kind": "MAS", "metadata": {"name": "e"}, "spec": {"agency": {"agents": []}}}
    empty["spec"]["topology"] = "star"
    result = validate_data(empty, source="m", kind="mas", base_dir=folder)
    assert not result.ok and any("at least one agent" in i.message for i in result.issues), result.issues
    ghost = _mas(STAR, workflow={"nodes": [{"id": "boss", "peers": ["ghost"]}]})
    named = validate_data(ghost, source="m", kind="mas", base_dir=folder)
    assert not named.ok and any("peers[0]" in i.message and "ghost" in i.message for i in named.issues)


def test_compile_runs_the_expansion(folder: Path) -> None:
    compiled = compile_manifest(_write(folder, "mas.yaml", _mas("pipeline", workers=2)), fill_defaults=False)
    assert compiled.agent_ids == ["boss", "worker-1", "worker-2"]
    assert workflow_peers(compiled.mas, "boss") == ["worker-1"]
    assert workflow_peers(compiled.mas, "worker-1") == ["worker-2"]
    assert compiled.mas["spec"]["workflow"]["entry"] == "boss"


def test_an_overlay_swaps_the_shape_without_touching_the_roster(folder: Path) -> None:
    path = _write(folder, "mas.yaml", _mas(STAR, workers=2))
    overlay = _write(
        folder,
        "mesh.yaml",
        {
            "apiVersion": "mas/v1",
            "kind": "Overlay",
            "metadata": {"name": "mesh"},
            "spec": {"target": {"kind": "MAS"}, "patch": {"topology": {"kind": "full_mesh"}}},
        },
    )
    star = compile_manifest(path, fill_defaults=False)
    mesh = compile_manifest(path, [overlay], fill_defaults=False)
    assert workflow_peers(star.mas, "worker-1") == []
    assert workflow_peers(mesh.mas, "worker-1") == ["boss", "worker-2"]
    assert mesh.agent_ids == star.agent_ids
    assert "params" not in mesh.mas["spec"]["topology"]  # replaced whole: the star's hub does not leak in


def test_a_star_reaches_its_leaves_but_delegates_only_to_what_the_manifest_writes(folder: Path) -> None:
    """The model gets no ``delegate_to_<id>`` tool for a peer the topology only makes reachable, and a pattern's
    next hop skips it; the send path still reaches it."""
    from mas.ctl.manifest.mas_agent_merge import enrich_entry_agent_for_delegation
    from mas.library.standard.lib.comm.delegation_policy import delegation_targets
    from mas.library.standard.plugins.design_patterns.linear import DeterministicLinearPlugin
    from mas.library.standard.plugins.send_api.builtin import DelegateTo
    from mas.runtime.contracts.delegation import reachable_peers
    from mas.runtime.contracts.send_api import neighbors

    workflow = {"nodes": [{"id": "boss", "delegates_to": ["worker-1"]}]}
    doc = _mas(STAR, workflow=workflow)
    doc["spec"]["agency"]["agents"] = [
        {"id": name, "ref": f"./agents/{name.split('-')[0]}.yaml"}
        for name in ("boss", "worker-1", "worker-2", "worker-3")
    ]
    compiled = compile_manifest(_write(folder, "mas.yaml", doc), fill_defaults=False)
    boss = {"metadata": {"name": "boss"}, "spec": {"behavior": {"delegation_style": "typed"}}}
    manifest = enrich_entry_agent_for_delegation(boss, compiled.mas, agent_id="boss")
    peers = manifest["spec"]["communication"]["peers"]
    assert peers == [{"id": "worker-1"}, {"id": "worker-2", "delegate": False}, {"id": "worker-3", "delegate": False}]
    tools = [t["name"] for t in DelegateTo().tools(neighbors(manifest, agent_id="boss"), manifest)]
    assert tools == ["delegate_to_worker-1"]
    config = SimpleNamespace(agent_spec=manifest["spec"], agent_id="boss")
    assert DeterministicLinearPlugin()._participants_from_spec(config) == ["worker-1"]
    assert delegation_targets(manifest, agent_id="boss") == ["worker-1"]
    assert reachable_peers(manifest, agent_id="boss") == ["worker-1", "worker-2", "worker-3"]


def test_a_star_takes_its_hub_and_leaves_from_groups() -> None:
    mas = _mas({"kind": "star", "params": {"hub": "boss", "members": ["boss", "worker"]}}, workers=4)
    out = expand_agency_groups(mas)
    assert workflow_peers(out, "boss") == [f"worker-{i}" for i in range(1, 5)]
    assert group_members(out)["leaves"] == [f"worker-{i}" for i in range(1, 5)]


def test_members_limit_the_shape_to_a_group_and_the_rest_stay_unlinked() -> None:
    out = expand_agency_groups(_mas({"kind": "ring", "params": {"members": "worker"}}, workers=3))
    assert workflow_peers(out, "worker-1") == ["worker-2", "worker-3"]
    assert workflow_peers(out, "boss") == []


def test_links_between_groups_expand_to_every_pair() -> None:
    topo = {"kind": "custom", "params": {"links": [["boss", "worker"]], "directed": True}}
    out = expand_agency_groups(_mas(topo, workers=2))
    assert workflow_peers(out, "boss") == ["worker-1", "worker-2"]


def test_a_group_changes_size_without_touching_the_topology() -> None:
    topo = {"kind": "star", "params": {"hub": "boss", "members": ["boss", "worker"]}}
    assert len(workflow_peers(expand_agency_groups(_mas(topo, workers=3)), "boss")) == 3
    assert len(workflow_peers(expand_agency_groups(_mas(topo, workers=7)), "boss")) == 7


def test_an_unknown_group_or_a_multi_agent_hub_is_refused() -> None:
    with pytest.raises(AgencyGroupError, match="neither an agent nor a group"):
        expand_agency_groups(_mas({"kind": "ring", "params": {"members": ["nobody"]}}))
    with pytest.raises(AgencyGroupError, match="must be one"):
        expand_agency_groups(_mas({"kind": "star", "params": {"hub": "worker"}}))


def test_member_name_renames_the_agents_of_a_count_group() -> None:
    mas = _mas({"kind": "star", "params": {"hub": "boss", "members": ["boss", "leaves"]}}, workers=2)
    mas["spec"]["agency"]["agents"][1].update({"id": "leaves", "member_name": "leaf-{id:02d}"})
    out = expand_agency_groups(mas)
    assert group_members(out)["leaves"] == ["leaf-01", "leaf-02"]
    assert workflow_peers(out, "boss") == ["leaf-01", "leaf-02"]
    assert all("member_name" not in row for row in out["spec"]["agency"]["agents"])


def test_a_bad_member_name_is_refused() -> None:
    for bad in ("leaf", 3):  # the schema: a string that uses {id}
        mas = _mas(None, workers=2)
        mas["spec"]["agency"]["agents"][1]["member_name"] = bad
        assert not validate_data(mas, kind="mas", resolve_refs=False).ok
    mas = _mas(None, workers=2)
    mas["spec"]["agency"]["agents"][1]["member_name"] = "{nope}-{id}"  # a template the format cannot fill
    with pytest.raises(AgencyGroupError, match="member_name"):
        expand_agency_groups(mas)


def test_a_full_mesh_can_publish_one_group_with_every_agent() -> None:
    out = expand_agency_groups(_mas({"kind": "full_mesh", "params": {"group": "all"}}, workers=2))
    assert group_members(out)["all"] == ["boss", "worker-1", "worker-2"]
    assert "all" not in group_members(expand_agency_groups(_mas("full_mesh")))


def test_a_ring_enters_at_its_first_agent() -> None:
    from mas.library.standard.plugins.topology.shapes import Ring

    assert Ring().entry(["a", "b", "c"], {}) == "a"
    assert Ring().entry([], {}) is None


def _overlay(folder: Path, name: str, patch: dict[str, Any]) -> Path:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Overlay",
        "metadata": {"name": name},
        "spec": {"target": {"kind": "MAS"}, "patch": patch},
    }
    return _write(folder, f"{name}.yaml", doc)


def test_an_overlay_patches_send_api_rows_by_name_else_by_type(folder: Path) -> None:
    doc = _mas("full_mesh", workers=1)
    doc["spec"]["send_api"] = [{"type": "send", "roster": "inline"}, {"type": "send", "name": "tell"}]
    path = _write(folder, "mas.yaml", doc)
    patched = compile_manifest(
        path,
        [
            _overlay(
                folder,
                "quiet",
                {"send_api": [{"type": "send", "roster": "none"}, {"type": "send", "name": "tell", "peers": ["b"]}]},
            )
        ],
        fill_defaults=False,
    )
    assert patched.mas["spec"]["send_api"] == [
        {"type": "send", "roster": "none"},
        {"type": "send", "name": "tell", "peers": ["b"]},
    ]
    added = compile_manifest(path, [_overlay(folder, "more", {"send_api": [{"type": "roster"}]})], fill_defaults=False)
    assert [r["type"] for r in added.mas["spec"]["send_api"]] == ["send", "send", "roster"]


def test_the_groups_a_count_and_a_shape_make_are_marked_and_declared_ones_are_not(folder: Path) -> None:
    from mas.ctl.manifest.mas_agent_merge import enrich_entry_agent_for_delegation

    doc = _mas(STAR, workers=2)
    doc["spec"]["agency"]["groups"] = {"crew": ["boss", "worker"]}
    compiled = compile_manifest(_write(folder, "mas.yaml", doc), fill_defaults=False)
    agency = compiled.mas["spec"]["agency"]
    assert set(agency["generated_groups"]) == {"worker", "hub", "leaves"} and "crew" not in agency["generated_groups"]
    base = {"metadata": {"name": "worker-1"}, "spec": {}}
    comm = enrich_entry_agent_for_delegation(base, compiled.mas, agent_id="boss")["spec"]["communication"]
    assert "worker" in comm["groups"] and "worker" in comm["generated_groups"]  # still addressable by patterns
    assert "crew" not in comm.get("generated_groups", [])
