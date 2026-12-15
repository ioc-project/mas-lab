#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The run hash covers what a run executes: the compiled manifest, its skills and plugins, the seed.

Driven through the real batch loop with a fake runner: a run that hits its entry calls the runner 0 times.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from mas.runtime import registry as plugin_registry
from scaling_support import isolate_lab_env
from test_run_cache_entry import _entries, _lab, _run, _Runner


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch) -> None:
    isolate_lab_env(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin_registry, "_instance", None)


def _edit(path: Path, change) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _skill(lab: Path, body: str, version: str = "") -> None:
    folder = lab / "skills" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    head = f"name: demo\ndescription: d\n{f'version: {version}' if version else ''}\n"
    (folder / "SKILL.md").write_text(f"---\n{head}---\n{body}\n", encoding="utf-8")


def _runs(lab: Path, tmp_path: Path, monkeypatch, **kw) -> int:
    runner = _Runner("ok")
    assert _run(lab, tmp_path, runner, monkeypatch, **kw)
    return runner.calls


def test_same_inputs_hit_and_a_skill_text_change_runs_again(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    _edit(lab / "agent.yaml", lambda d: d["spec"].update(skills=["demo"]))
    _skill(lab, "Answer briefly.")
    assert _runs(lab, tmp_path, monkeypatch) == 1
    assert _runs(lab, tmp_path, monkeypatch) == 0  # nothing changed: the same hash
    _skill(lab, "Answer at length.")
    assert _runs(lab, tmp_path, monkeypatch) == 1  # the skill's text is in the hash
    assert len(_entries(tmp_path)) == 2


def test_a_versioned_skill_counts_by_its_version(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    _edit(lab / "agent.yaml", lambda d: d["spec"].update(skills=["demo"]))
    _skill(lab, "Answer briefly.", version="1.0")
    assert _runs(lab, tmp_path, monkeypatch) == 1
    _skill(lab, "Answer at length.", version="1.0")
    assert _runs(lab, tmp_path, monkeypatch) == 0  # same name and version: the same skill
    _skill(lab, "Answer at length.", version="1.1")
    assert _runs(lab, tmp_path, monkeypatch) == 1


def test_a_plugin_code_change_runs_again(tmp_path: Path, monkeypatch) -> None:
    code = tmp_path / "plugins"
    code.mkdir()
    module = code / "hash_probe_cm.py"
    module.write_text("class ProbeCM:\n    pass\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(code))
    monkeypatch.delitem(sys.modules, "hash_probe_cm", raising=False)
    import hash_probe_cm

    plugin_registry.register_plugin("mas.cm.hash-probe", hash_probe_cm.ProbeCM, shortcuts=["hash-probe"])
    lab = _lab(tmp_path)
    _edit(lab / "agent.yaml", lambda d: d["spec"].update(context_manager={"type": "hash-probe"}))
    assert _runs(lab, tmp_path, monkeypatch) == 1
    assert _runs(lab, tmp_path, monkeypatch) == 0
    module.write_text("class ProbeCM:\n    limit = 2\n", encoding="utf-8")
    assert _runs(lab, tmp_path, monkeypatch) == 1  # the plugin's code is in the hash


def test_a_compiled_field_an_override_and_the_seed_are_in_the_hash(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert _runs(lab, tmp_path, monkeypatch) == 1
    # A field the loaded config never carried (the memory binding) changes the compiled agent.
    _edit(lab / "agent.yaml", lambda d: d["spec"].update(memory="semantic"))
    assert _runs(lab, tmp_path, monkeypatch) == 1
    assert _runs(lab, tmp_path, monkeypatch) == 0
    _edit(lab / "experiment.yaml", lambda d: d["experiment"].update(overrides=[".agent.spec.description=other"]))
    assert _runs(lab, tmp_path, monkeypatch) == 1
    _edit(lab / "experiment.yaml", lambda d: d["experiment"].update(seed=7))
    assert _runs(lab, tmp_path, monkeypatch) == 1
    assert _runs(lab, tmp_path, monkeypatch) == 0
    assert len(_entries(tmp_path)) == 4


def test_the_model_data_is_recorded_per_run_and_never_changes_the_hash(tmp_path: Path) -> None:
    import json

    from mas.lab.benchmark.cache.run_identity import model_data_of, without_model_data
    from mas.lab.benchmark.cache.trace_store import run_identity, write_cache_inputs

    record = {"data_version": "2026.12.15", "mode": "explicit", "decided_by": "model data"}
    row = {"id": "main", "model": "claude-x", "model_data": record}
    compiled = {"mas": {"spec": {}}, "agents": {"a": {"spec": {"models": [row]}}, "b": {"spec": {"models": []}}}}
    assert model_data_of(compiled) == {"a": {"main": record}}
    assert model_data_of({"agent": {"spec": {"models": [row]}}}) == {"agent": {"main": record}}
    assert model_data_of(None) == {}

    newer = json.loads(json.dumps(compiled))
    newer["agents"]["a"]["spec"]["models"][0]["model_data"] = {**record, "data_version": "2027.01.01"}
    assert run_identity(compiled=without_model_data(compiled)) == run_identity(compiled=without_model_data(newer))
    assert without_model_data(compiled)["agents"]["a"]["spec"]["models"] == [{"id": "main", "model": "claude-x"}]
    assert compiled["agents"]["a"]["spec"]["models"][0]["model_data"] == record  # the input is not changed
    assert without_model_data(None) is None

    write_cache_inputs(tmp_path, "h", {"inputs": {"user": "hi"}}, 0, 0, {}, model_data=model_data_of(compiled))
    assert json.loads((tmp_path / "run.json").read_text())["model_data"] == {"a": {"main": record}}
    write_cache_inputs(tmp_path, "h", {"inputs": {"user": "hi"}}, 0, 0, {})
    assert "model_data" not in json.loads((tmp_path / "run.json").read_text())
