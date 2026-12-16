#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The MAS Lab build is recorded in an entry, never used to reject it; frozen runs are warned about."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from mas.ctl.run_record import mas_lab_build
from mas.lab.benchmark.cache import version
from mas.lab.benchmark.run_manager.stats import count_frozen_runs, run_cache_versions
from mas.lab.cli.commands.benchmark.freeze import freeze_cmd
from mas.runtime import registry as plugin_registry
from scaling_support import isolate_lab_env
from test_run_cache_entry import _entries, _lab, _run, _Runner


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch) -> None:
    isolate_lab_env(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin_registry, "_instance", None)


def _built_by(entry: Path, mas_lab_version: str | None) -> None:
    run = json.loads((entry / "run.json").read_text())
    run.pop("mas_lab_version")
    if mas_lab_version is not None:
        run["mas_lab_version"] = mas_lab_version
    (entry / "run.json").write_text(json.dumps(run))


def test_the_build_is_fine_grained_and_recorded_in_the_entry(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("a"), monkeypatch)
    (entry,) = _entries(tmp_path)
    build = mas_lab_build()
    assert version.entry_build(entry) == build
    assert build["mas_lab_version"] != "unknown"
    if build["mas_lab_commit"] != "unknown":  # a git checkout: release, commits since it, commit
        assert re.match(r"\d+(\.\d+)*-\d+-g[0-9a-f]+", build["mas_lab_version"])
    versions = run_cache_versions(tmp_path / "out", tmp_path / "cache")
    assert sum(versions.values()) == 1


@pytest.mark.parametrize("recorded", ["0.0.1-3-gabcdef0", None])
def test_an_entry_from_any_build_is_still_a_hit(tmp_path: Path, monkeypatch, recorded) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("old"), monkeypatch)
    (entry,) = _entries(tmp_path)
    _built_by(entry, recorded)

    runner = _Runner("new")
    assert _run(lab, tmp_path, runner, monkeypatch)
    assert runner.calls == 0
    assert json.loads((entry / "result.json").read_text())["output"] == "old"


def test_frozen_runs_are_warned_about_on_every_run_and_in_show(tmp_path: Path, monkeypatch, caplog) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("old"), monkeypatch)
    result = CliRunner().invoke(freeze_cmd, [str(tmp_path / "out"), "--trace-cache", str(tmp_path / "cache")])
    assert result.exit_code == 0, result.output
    assert count_frozen_runs(tmp_path / "out", tmp_path / "cache") == 1

    for _ in range(2):  # every time, not only the first
        caplog.clear()
        runner = _Runner("never")
        with caplog.at_level(logging.WARNING):
            assert _run(lab, tmp_path, runner, monkeypatch)
        assert runner.calls == 0
        assert any("frozen run(s) were kept as they are" in r.getMessage() for r in caplog.records)
