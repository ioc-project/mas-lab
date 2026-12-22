# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The catalog of the machines and the checks made when they load."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from mas.runtime.edge.bus import UndeclaredAnswer
from mas.runtime.machines import catalog, checks, groups, spec
from mas.runtime.machines.coupling import load_coupling
from mas.runtime.machines.effects import Effect

MACHINES = Path(spec.__file__).parent


def test_the_catalog_names_every_command_with_its_executor_and_is_deterministic():
    first = catalog.render(catalog.catalog(("host_serve",)))
    assert first == catalog.render(catalog.catalog(("host_serve",)))
    data = json.loads(first)
    commands = {c["name"]: c for m in data["machines"] for c in m["commands"]}
    assert set(commands) == set(groups.commands("host"))
    assert commands["host.take"]["executor"] == "E-HOST"
    assert commands["host.take"]["asked_by"]
    assert all(c["registered"] and c["outer"] for c in commands.values())
    assert all(m["claims"] for m in data["machines"])


def test_the_catalog_covers_every_machine_of_the_library_and_the_ones_the_libraries_ship():
    names = [m["name"] for m in catalog.catalog()["machines"]]
    assert names == list(catalog.every_name()) and names[: len(spec.NAMES)] == list(spec.NAMES)
    assert set(names[len(spec.NAMES) :]) == set(spec.shipped()) - set(spec.NAMES)
    assert "host_serve" in catalog.markdown(catalog.catalog(("host_serve",)))


@pytest.mark.parametrize("name", [*spec.NAMES, *sorted(spec.shipped())])
def test_the_machines_pass_every_load_time_check(name):
    machine = spec.machine_named(name)
    assert checks.answer_problems(machine) == []
    assert checks.executor_problems(machine) == []
    checks.raise_undeclared(machine)


def test_an_effect_that_may_answer_what_the_table_has_no_input_for_is_refused():
    machine = spec.load("host_serve")
    registry = {"host.take": Effect("host.take", "c/v1", ("surprise",), lambda c: None, outer=True)}
    with pytest.raises(UndeclaredAnswer, match="surprise"):
        checks.raise_undeclared(replace(machine, effects=(("take", "host.take", ()),)), registry)


def test_an_unregistered_effect_and_a_group_without_executor_are_reported():
    machine = replace(spec.load("lock"), effects=(("x", "nowhere.thing", ()),))
    assert any("not registered" in p for p in checks.answer_problems(machine))
    assert any("no executor" in p for p in checks.executor_problems(machine))


def test_the_host_coupling_passes_the_coupling_check():
    assert checks.coupling_problems(load_coupling("host")) == []


def test_the_import_lint_refuses_an_executor_and_the_world_and_passes_the_machine_modules():
    bad = "import time\nfrom mas.runtime.driver.executors import EXECUTORS\nimport os\nfrom secrets import token_hex\n"
    assert checks.import_problems(bad) == [
        "module: imports mas.runtime.driver.executors",
        "module: imports mas.runtime.driver.executors.EXECUTORS",
        "module: imports secrets",
        "module: imports secrets.token_hex",
        "module: imports time",
    ]
    for module in ("spec", "effects", "coupling", "runner", "groups", "checks", "catalog"):
        assert checks.import_problems((MACHINES / f"{module}.py").read_text(encoding="utf-8"), module) == []


def test_a_machine_file_with_a_group_nobody_serves_is_refused_at_load(tmp_path: Path) -> None:
    text = (MACHINES / "specs" / "host_serve.yaml").read_text(encoding="utf-8")
    text = text.replace("host.deliver", "unheard.deliver")
    path = tmp_path / "host_serve.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="unheard.deliver"):
        spec.load_file(path)
