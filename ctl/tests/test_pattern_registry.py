#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

from pathlib import Path

from mas.ctl.compose.pattern_registry import pattern_for_agent, resolve_design_pattern_registry_id


def test_resolve_design_pattern_cot():
    assert resolve_design_pattern_registry_id({"type": "cot"}) == "cot@v1"
    assert resolve_design_pattern_registry_id("cot") == "cot@v1"


def test_resolve_design_pattern_plan_execute_alias():
    assert resolve_design_pattern_registry_id({"type": "plan-execute"}) == "plan_execute@v1"


def test_resolve_design_pattern_defaults_react():
    assert resolve_design_pattern_registry_id(None) == "react@v1"


def test_pattern_for_agent_reads_non_entry_agent_yaml(tmp_path: Path):
    specialist = tmp_path / "flights.yaml"
    specialist.write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata:\n  name: flights\nspec:\n  design_pattern:\n    type: cot\n",
        encoding="utf-8",
    )
    mas = {
        "spec": {
            "agency": {
                "agents": [
                    {"id": "broker", "ref": "./broker.yaml"},
                    {"id": "flights", "ref": "./flights.yaml"},
                ]
            }
        }
    }
    assert pattern_for_agent(mas, "flights", mas_base_dir=tmp_path) == "cot@v1"


def test_pattern_for_agent_reads_the_patched_pattern_of_a_count_member(tmp_path: Path):
    """An overlay patch on a count group reaches each member, and the pattern named is the patched one."""
    from mas.ctl.manifest.agency_groups import expand_agency_groups
    from mas.ctl.overlay import rekey_agent_patches

    (tmp_path / "guest.yaml").write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata:\n  name: guest\nspec:\n  design_pattern:\n    type: cot\n",
        encoding="utf-8",
    )
    mas = expand_agency_groups(
        {
            "spec": {
                "agency": {
                    "agents": [
                        {"id": "host", "ref": "./guest.yaml"},
                        {"id": "guest", "ref": "./guest.yaml", "count": 2},
                    ]
                },
                "workflow": {"entry": "host"},
            }
        }
    )
    patches = rekey_agent_patches({"guest": {"design_pattern": {"type": "state_machine"}}}, mas)
    assert pattern_for_agent(mas, "guest-1", mas_base_dir=tmp_path) == "cot@v1"
    assert pattern_for_agent(mas, "guest-2", mas_base_dir=tmp_path, agent_patches=patches) == "state_machine@v1"


def test_every_design_pattern_resolves_by_the_id_compose_writes():
    """The prompt's protocol lines are looked up by ``<type>@v1``; a pattern that does not resolve gets none."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    missing = [
        name
        for name in (e.urn.rsplit(".", 1)[-1] for e in registry._entries_for_type("design_pattern"))
        if registry.get("design_pattern", f"{name}@v1") is None
    ]
    assert not missing
