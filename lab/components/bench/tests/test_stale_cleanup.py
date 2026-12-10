#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from pathlib import Path

from mas.lab.benchmark.cache.refs import link_run
from mas.lab.benchmark.stale_cleanup import clean_stale_scenarios, find_stale_scenario_dirs


def _write_run(output_dir: Path, scenario: str, item: str, run: str, entry: Path) -> Path:
    run_dir = output_dir / scenario / item / run
    run_dir.mkdir(parents=True)
    link_run(run_dir, entry)
    return run_dir


def test_find_stale_scenario_dirs(tmp_path: Path) -> None:
    out = tmp_path / "bench"
    _write_run(out, "baseline", "item1", "r1", tmp_path / "tc" / "aaa")
    _write_run(out, "full", "item1", "r1", tmp_path / "tc" / "bbb")
    stale = find_stale_scenario_dirs(out, ["baseline"])
    assert [p.name for p in stale] == ["full"]


def test_a_stale_scenario_takes_only_the_entries_nothing_else_uses(tmp_path: Path) -> None:
    out = tmp_path / "bench"
    tc_root = tmp_path / "trace-cache"
    run_a = _write_run(out, "full", "item1", "r1", tc_root / "shared")
    _write_run(tmp_path / "other-bench", "keep", "item1", "r1", tc_root / "shared")
    _write_run(out, "full", "item1", "r2", tc_root / "solo")

    common = {"experiment_yaml": tmp_path / "experiment.yaml", "trace_cache_dir": tc_root}
    dry = clean_stale_scenarios(out, ["baseline"], dry_run=True, **common)
    assert dry.removed_trace_cache_hashes == ["solo"] and run_a.is_dir()

    report = clean_stale_scenarios(out, ["baseline"], dry_run=False, **common)
    assert [p.name for p in report.removed_scenario_dirs] == ["full"]
    assert report.removed_trace_cache_hashes == ["solo"]
    assert not (tc_root / "solo").exists()
    assert (tc_root / "shared").exists()
    assert not run_a.parent.parent.exists()


def _clean_args(out: Path, tmp_path: Path, **kw):
    from types import SimpleNamespace

    return SimpleNamespace(
        experiment_yaml=str(tmp_path / "experiment.yaml"),
        output_dir=out,
        dry_run=kw.get("dry_run", False),
        keep_traces=False,
        scenarios=kw.get("scenarios"),
    )


def test_clean_prunes_only_entries_nobody_references(tmp_path: Path, monkeypatch) -> None:
    # Kills: `benchmark clean` deleting an entry another results folder (anywhere in the
    # workspace) still has a ref to, and never pruning once the run dirs were gone (order bug).
    import mas.lab.benchmark.cli.clean as clean_mod

    tc_root = tmp_path / "trace-cache"
    out = tmp_path / "labs" / "mine" / "bench"
    shared, solo = tc_root / "shared", tc_root / "solo"
    for entry in (shared, solo):
        (entry / "traces").mkdir(parents=True)
    _write_run(out, "full", "item1", "r1", shared)
    _write_run(out, "full", "item1", "r2", solo)
    _write_run(tmp_path / "elsewhere" / "other-lab", "keep", "item1", "r1", shared)
    monkeypatch.setattr(clean_mod, "_get_trace_cache_dir", lambda *a, **k: tc_root)

    assert clean_mod.clean_command(_clean_args(out, tmp_path, dry_run=True)) == 0
    assert shared.exists() and solo.exists()
    assert clean_mod.clean_command(_clean_args(out, tmp_path)) == 0
    assert shared.exists()
    assert not solo.exists()
    assert not (out / "full" / "item1" / "r1").exists()
