#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A Control's plugin set is checked against the maps the plugin cards declare."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from mas.ctl.session.flavour_control import ControlError, control_lists_for_agent
from mas.ctl.session.flavour_control.plugins import map_dependency_findings
from mas.runtime.registry import PluginEntry, get_registry


def _entry(name: str, *, publishes: tuple[str, ...] = (), reads: tuple[str, ...] = ()) -> PluginEntry:
    effects = {"writes": [f".state.{n}" for n in publishes], "reads": [f".state.{n}" for n in reads]}
    return PluginEntry(
        urn=f"mas.gov.{name}", shortcuts=[name], attributes={"plugin_type": "governance", "effects": effects}
    )


@pytest.fixture
def cards() -> Iterator[None]:
    registry = get_registry()
    entries = [
        _entry("dep_reader", reads=("dep_seen", "usage")),
        _entry("dep_writer", publishes=("dep_seen",)),
        _entry("dep_rival", publishes=("dep_seen",)),
        _entry("dep_kernel", publishes=("roster",)),
    ]
    for entry in entries:
        registry.register(entry)
    yield
    for entry in entries:
        registry.unregister(entry.urn)


def test_a_read_without_its_publisher_names_the_plugin_to_enable(cards: None) -> None:
    (message,) = map_dependency_findings({"governance": ["dep_reader"]})
    assert "reads map 'dep_seen'" in message and "enable mas.gov.dep_rival or mas.gov.dep_writer" in message
    assert map_dependency_findings({"governance": ["dep_reader", "dep_writer"]}) == []
    assert map_dependency_findings({"governance": ["dep_reader"]}, reads=False) == []


def test_two_publishers_and_a_kernel_map_are_refused(cards: None) -> None:
    (two,) = map_dependency_findings({"governance": ["dep_writer", "dep_rival"]})
    assert "two publishers" in two
    (kernel,) = map_dependency_findings({"governance": ["dep_kernel"]})
    assert "kernel owns" in kernel


def test_the_agent_load_refuses_an_unmet_read(cards: None) -> None:
    row = {"kind": "Control", "agents": "$all", "spec": {"governance": ["dep_reader"]}}
    with pytest.raises(ControlError, match="enable mas.gov.dep_rival or mas.gov.dep_writer"):
        control_lists_for_agent([row], agent_id="a")


def test_the_session_roster_gives_every_agent_the_whole_session() -> None:
    from types import SimpleNamespace

    from mas.ctl.compose.roster import fill_session_roster
    from mas.runtime.driver.instance import RuntimeInstance
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.state.kernel_maps import ROSTER_MAP

    instances = {}
    for name, model in (("lead", "m1"), ("aide", "m2")):
        inst = RuntimeInstance.from_parts(config=KernelConfig(agent_id=name), enable_observability=False)
        inst.driver.engine = SimpleNamespace(model=model)
        instances[name] = inst
    mas = {"spec": {"workflow": {"nodes": [{"id": "lead", "role": "planner"}]}}}
    bind = SimpleNamespace(composed_application=SimpleNamespace(config=mas))
    fill_session_roster(bind, instances)  # type: ignore[arg-type]
    for inst in instances.values():
        rows = inst.kernel.config.state.view(ROSTER_MAP).agents
        assert {a: (r.role, r.model) for a, r in rows.items()} == {"lead": ("planner", "m1"), "aide": ("", "m2")}
