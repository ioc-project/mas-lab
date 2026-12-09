#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run is named by its folder (name under the labs root, or path). There is no "last" run and no pointer file."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mas.lab.benchmark.metadata import BenchmarkMetadata, BenchmarkStatus
from mas.lab.benchmark.run_manager.manager import BenchmarkRunManager


def _run(folder: Path) -> BenchmarkMetadata:
    folder.mkdir(parents=True)
    meta = BenchmarkMetadata(
        timestamp=datetime(2026, 9, 24, 1, 0, 0),  # type: ignore[arg-type]
        experiment_name="demo",
        experiment_description="",
        experiment_yaml_path=str(folder / "experiment.yaml"),
        status=BenchmarkStatus.COMPLETED,
        total_scenarios=1,
    )
    meta.to_yaml(folder / "metadata.yaml")
    return meta


def test_a_run_folder_outside_every_search_root_is_found_by_its_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    elsewhere = tmp_path / "mnt" / "exp1"
    _run(elsewhere)
    manager = BenchmarkRunManager(benchmarks_root=tmp_path / "labs")
    assert manager.get_run("exp1") is None  # not under the labs root: the name alone does not find it
    found = manager.get_run(str(elsewhere))
    assert found is not None and found[1] == elsewhere


def test_there_is_no_last_run_pointer(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    manager = BenchmarkRunManager(benchmarks_root=tmp_path / "labs")
    assert not hasattr(manager, "get_last_run") and not hasattr(manager, "record_last_run")
    assert manager.get_run("last") is None
    assert not (tmp_path / "state").exists()


def test_a_run_is_found_by_its_folder_name_under_the_labs_root(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    labs = tmp_path / "labs"
    _run(labs / "exp1")
    manager = BenchmarkRunManager(benchmarks_root=labs)
    found = manager.get_run("exp1")
    assert found is not None and found[1] == labs / "exp1"
    assert manager.get_run("exp2") is None


def test_an_old_metadata_file_with_a_benchmark_id_key_still_loads(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    labs = tmp_path / "labs"
    _run(labs / "exp1")
    path = labs / "exp1" / "metadata.yaml"
    path.write_text("benchmark_id: 0b9e0f7c-1111-2222-3333-444455556666\n" + path.read_text())
    found = BenchmarkRunManager(benchmarks_root=labs).get_run("exp1")
    assert found is not None and not hasattr(found[0], "benchmark_id")
    found[0].to_yaml(path)
    assert "benchmark_id" not in path.read_text()


def test_an_old_state_file_with_a_benchmark_id_key_still_loads(tmp_path):
    from mas.lab.benchmark.state import EnhancedBenchmarkState

    path = tmp_path / "state.json"
    path.write_text('{"benchmark_id": "old", "total_scenarios": 2, "scenarios": {}}')
    state = EnhancedBenchmarkState.from_json(path)
    assert state.total_scenarios == 2
    state.to_json(path)
    assert "benchmark_id" not in path.read_text()
