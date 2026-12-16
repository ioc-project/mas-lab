#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run-cache entry keeps one ref per run folder that uses it, and goes with its last ref.

Driven through the real batch loop with a fake runner, then through the cleaners.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.ctl.run_record import mas_lab_build
from mas.lab.benchmark.cache.refs import REF, live_refs
from mas.runtime import registry as plugin_registry
from scaling_support import isolate_lab_env
from test_frozen_results import _change_agent
from test_run_cache_entry import _entries, _lab, _run, _run_folder, _Runner


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch) -> None:
    isolate_lab_env(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin_registry, "_instance", None)


def _two_experiments(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path, Path]:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("built"), monkeypatch)
    assert _run(_lab(tmp_path, name="other"), tmp_path, _Runner("never"), monkeypatch, out="out-other")
    (entry,) = _entries(tmp_path)
    return lab, entry, _run_folder(tmp_path), _run_folder(tmp_path, out="out-other")


def test_every_run_folder_that_uses_an_entry_is_one_of_its_refs(tmp_path: Path, monkeypatch) -> None:
    _lab_a, entry, first, second = _two_experiments(tmp_path, monkeypatch)
    assert live_refs(entry) == {first.resolve(): REF, second.resolve(): REF}

    shutil.rmtree(second)  # a run folder deleted by hand: its ref is dead and pruned on read
    assert live_refs(entry) == {first.resolve(): REF}
    assert len(list((entry / "refs").iterdir())) == 1


def test_an_entry_goes_with_its_last_ref(tmp_path: Path, monkeypatch) -> None:
    from mas.lab.benchmark.cli.clean import clean_command

    lab, entry, first, second = _two_experiments(tmp_path, monkeypatch)
    monkeypatch.setenv("MAS_TRACE_CACHE", str(tmp_path / "cache"))

    def clean(out: str, dry_run: bool = False) -> None:
        args = SimpleNamespace(
            experiment_yaml=lab / "experiment.yaml",
            scenarios=None,
            dry_run=dry_run,
            keep_traces=False,
            output_dir=tmp_path / out,
        )
        assert clean_command(args) == 0

    clean("out")  # the other experiment still uses the entry
    assert not first.exists() and entry.is_dir()
    assert live_refs(entry) == {second.resolve(): REF}

    clean("out-other", dry_run=True)
    assert second.is_dir() and entry.is_dir()
    clean("out-other")  # its last ref
    assert not second.exists() and not entry.exists()


def test_a_run_folder_that_moves_to_another_hash_leaves_its_old_entry(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("first"), monkeypatch)
    (old,) = _entries(tmp_path)
    _change_agent(lab)  # a new run hash
    assert _run(lab, tmp_path, _Runner("second"), monkeypatch)
    (new,) = [e for e in _entries(tmp_path) if e != old]
    assert live_refs(old) == {}
    assert live_refs(new) == {_run_folder(tmp_path).resolve(): REF}


def test_a_live_run_records_the_mas_lab_that_built_the_entry(tmp_path: Path, monkeypatch) -> None:
    assert _run(_lab(tmp_path), tmp_path, _Runner("built"), monkeypatch)
    (entry,) = _entries(tmp_path)
    run = json.loads((entry / "run.json").read_text())
    assert {k: run[k] for k in ("mas_lab_version", "mas_lab_commit")} == mas_lab_build()
    assert run["mas_lab_version"] != "unknown"
    assert run["mas_lab_commit"] != "unknown"
