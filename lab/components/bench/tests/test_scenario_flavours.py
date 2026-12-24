#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A scenario's `flavour:` is a path, a name beside the experiment, or a bundled name; anything else is an error."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.schedule.run_batch.prepare import resolve_scenario_flavours, scenario_flavour_path

FLAVOUR = "apiVersion: flavour/v1\nkind: Flavour\nmetadata: {name: extra}\nspec: {bind: {}}\n"


def _loaded(tmp_path: Path, flavour: str | None):
    scenario = SimpleNamespace(flavour=flavour)
    exp = SimpleNamespace(get_scenario=lambda sid: scenario)
    return SimpleNamespace(exp=exp, experiment_yaml=tmp_path / "experiment.yaml")


@pytest.fixture
def lab(tmp_path: Path) -> Path:
    (tmp_path / "flavours").mkdir()
    (tmp_path / "flavours" / "extra.yaml").write_text(FLAVOUR, encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "other.yaml").write_text(FLAVOUR, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("name", ["extra", "./flavours/extra.yaml", "elsewhere/other.yaml", "prod"])
def test_a_name_a_path_and_a_bundled_name_all_resolve(lab: Path, name: str) -> None:
    found = resolve_scenario_flavours(_loaded(lab, name), ["s1"], "local")
    assert set(found) == {"s1"}


def test_the_path_is_relative_to_the_experiment_file_not_to_the_shell(lab: Path, monkeypatch) -> None:
    monkeypatch.chdir("/")
    assert scenario_flavour_path("./flavours/extra.yaml", lab / "experiment.yaml") == lab / "flavours" / "extra.yaml"


@pytest.mark.parametrize("name", ["nosuch", "./flavours/nosuch.yaml"])
def test_a_flavour_nothing_resolves_is_an_error_not_a_silent_default(lab: Path, name: str) -> None:
    with pytest.raises(FileNotFoundError, match="scenario 's1': flavour"):
        resolve_scenario_flavours(_loaded(lab, name), ["s1"], "local")


def test_the_default_flavour_name_and_no_flavour_need_no_file(lab: Path) -> None:
    assert resolve_scenario_flavours(_loaded(lab, "local"), ["s1"], "local") == {}
    assert resolve_scenario_flavours(_loaded(lab, None), ["s1"], "local") == {}
