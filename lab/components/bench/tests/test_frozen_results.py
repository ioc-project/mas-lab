#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Frozen runs are kept as the good ones: never re-executed, overwritten or cleaned.

Driven through the real batch loop with a fake runner (a run kept as a hit calls the runner 0 times).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner
from mas.lab.benchmark.cache.refs import FROZEN, REF, freeze, is_frozen, live_refs
from mas.lab.cli.commands.benchmark.freeze import freeze_cmd, unfreeze_cmd
from mas.runtime import registry as plugin_registry
from scaling_support import isolate_lab_env
from test_run_cache_entry import _entries, _lab, _run, _run_folder, _Runner, _snapshot


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch) -> None:
    isolate_lab_env(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin_registry, "_instance", None)


def _cli(cmd, *args: str) -> str:
    result = CliRunner().invoke(cmd, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _change_agent(lab: Path) -> None:
    doc = yaml.safe_load((lab / "agent.yaml").read_text(encoding="utf-8"))
    doc["spec"]["description"] = "a changed agent"
    (lab / "agent.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")


def _frozen_lab(tmp_path: Path, monkeypatch, *, results: str = "out", **kw) -> tuple[Path, Path]:
    lab = _lab(tmp_path, **kw)
    assert _run(lab, tmp_path, _Runner("good"), monkeypatch)
    out = _cli(freeze_cmd, str(tmp_path / results), "--trace-cache", str(tmp_path / "cache"))
    assert "1 run(s) frozen" in out
    (entry,) = _entries(tmp_path)
    return lab, entry


def test_a_frozen_run_is_kept_through_a_spec_change_and_force(tmp_path: Path, monkeypatch) -> None:
    lab, entry = _frozen_lab(tmp_path, monkeypatch)
    folder = _run_folder(tmp_path)
    assert is_frozen(folder) and live_refs(entry) == {folder.resolve(): FROZEN}
    folder_before, entry_before = _snapshot(folder), _snapshot(entry)

    _change_agent(lab)  # a new run hash
    runner = _Runner("never")
    assert _run(lab, tmp_path, runner, monkeypatch, force=True)
    assert runner.calls == 0
    assert _snapshot(folder) == folder_before  # nothing rewritten in the frozen run folder
    assert _snapshot(entry) == entry_before
    assert _entries(tmp_path) == [entry]  # the new hash got no entry
    rows = list((tmp_path / "out" / "results.csv").read_text().splitlines())
    assert len(rows) == 2 and ",ok," in rows[1]


def test_force_finds_a_frozen_run_in_the_runs_own_cache(tmp_path: Path, monkeypatch) -> None:
    """With no ``traces`` link only ``.run_ref`` names the entry: --force looks in the run's own cache."""
    lab, entry = _frozen_lab(tmp_path, monkeypatch)
    folder = _run_folder(tmp_path)
    (folder / "keep.txt").write_text("untouched", encoding="utf-8")
    (folder / "traces").unlink()  # a link that could not be made (the pointer is then the only way)
    assert is_frozen(folder, tmp_path / "cache") and not is_frozen(folder)
    runner = _Runner("never")
    assert _run(lab, tmp_path, runner, monkeypatch, force=True)
    assert runner.calls == 0
    assert (folder / "keep.txt").read_text(encoding="utf-8") == "untouched"  # --force kept the folder
    assert live_refs(entry) == {folder.resolve(): FROZEN}


def test_an_entry_a_frozen_run_holds_is_never_rebuilt(tmp_path: Path, monkeypatch) -> None:
    _lab_a, entry = _frozen_lab(tmp_path, monkeypatch)
    before = _snapshot(entry)
    # Another experiment, same inputs (same hash), forced: it reuses the frozen entry.
    other = _Runner("never")
    assert _run(_lab(tmp_path, name="other"), tmp_path, other, monkeypatch, force=True, out="out-other")
    assert other.calls == 0
    assert _snapshot(entry) == before
    other_folder = _run_folder(tmp_path, out="out-other")
    assert json.loads((other_folder / "run_info.json").read_text())["run_hash"] == entry.name
    assert live_refs(entry) == {_run_folder(tmp_path).resolve(): FROZEN, other_folder.resolve(): REF}


def test_unfreeze_lets_force_run_again(tmp_path: Path, monkeypatch) -> None:
    lab, entry = _frozen_lab(tmp_path, monkeypatch)
    out = _cli(unfreeze_cmd, str(tmp_path / "out"), "--trace-cache", str(tmp_path / "cache"))
    assert "1 run(s) unfrozen" in out
    assert not is_frozen(_run_folder(tmp_path)) and live_refs(entry) == {_run_folder(tmp_path).resolve(): REF}
    runner = _Runner("again")
    assert _run(lab, tmp_path, runner, monkeypatch, force=True)
    assert runner.calls == 1
    assert json.loads((entry / "result.json").read_text())["output"] == "again"


def test_a_failed_run_is_not_frozen(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert not _run(lab, tmp_path, _Runner(None), monkeypatch)
    assert freeze(_run_folder(tmp_path), tmp_path / "cache") == "the run did not finish ok"
    assert "0 run(s) frozen" in _cli(freeze_cmd, str(tmp_path / "out"), "--trace-cache", str(tmp_path / "cache"))
    assert not is_frozen(_run_folder(tmp_path), tmp_path / "cache")


def test_cleaners_skip_frozen_runs_and_entries(tmp_path: Path, monkeypatch) -> None:
    from mas.lab.benchmark.cli.clean import clean_command
    from mas.lab.benchmark.stale_cleanup import clean_stale_scenarios

    lab, entry = _frozen_lab(tmp_path, monkeypatch, results="out/a", scenarios=("a", "b"))
    folder = _run_folder(tmp_path, "a")
    monkeypatch.setenv("MAS_TRACE_CACHE", str(tmp_path / "cache"))

    # Scenario "a" leaves the experiment: its folder holds a frozen run, so it is not stale.
    report = clean_stale_scenarios(
        tmp_path / "out", ["b"], experiment_yaml=lab / "experiment.yaml", trace_cache_dir=tmp_path / "cache"
    )
    assert report.removed_scenario_dirs == [] and folder.is_dir()

    args = SimpleNamespace(
        experiment_yaml=lab / "experiment.yaml",
        scenarios=None,
        dry_run=False,
        keep_traces=False,
        output_dir=tmp_path / "out",
    )
    assert clean_command(args) == 0
    assert is_frozen(folder) and entry.is_dir()  # the frozen run and the entry it holds stay

    # --force keeps the frozen run folder too.
    assert _run(lab, tmp_path, _Runner("never"), monkeypatch, force=True)
    assert is_frozen(folder)


def test_restart_refuses_a_frozen_run(tmp_path: Path, monkeypatch) -> None:
    from mas.lab.benchmark.engine import restart_mas_run

    lab, _entry = _frozen_lab(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="frozen"):
        asyncio.run(
            restart_mas_run(
                run_dir=tmp_path / "out", experiment_yaml=lab / "experiment.yaml", run_id="a__item1__r1", progress=False
            )
        )
