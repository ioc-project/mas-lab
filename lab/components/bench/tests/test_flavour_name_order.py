#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The flavour a benchmark run uses: the flag, then the experiment, then ``config.yaml``, then ``local``."""

from __future__ import annotations

from mas.lab.benchmark.schedule.run_batch.load import resolve_flavour_name


def test_flag_then_experiment_then_config_then_local(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MAS_WORKSPACE_ROOT", str(tmp_path))
    assert resolve_flavour_name(None, None, tmp_path) == "local"
    (tmp_path / "config.yaml").write_text("mas_lab:\n  benchmark_flavour: prod\n", encoding="utf-8")
    assert resolve_flavour_name(None, None, tmp_path) == "prod"
    assert resolve_flavour_name(None, "dev", tmp_path) == "dev"
    assert resolve_flavour_name("ci", "dev", tmp_path) == "ci"
