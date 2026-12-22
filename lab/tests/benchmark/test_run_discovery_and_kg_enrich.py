#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from mas.lab.benchmark.schedule.run_discovery import discover_benchmark_runs


def test_discover_benchmark_runs(tmp_path: Path) -> None:
    base = tmp_path / "exp"
    run_dir = base / "full" / "item1" / "r1"
    run_dir.mkdir(parents=True)
    (base / "data" / "plot-x").mkdir(parents=True)

    runs = discover_benchmark_runs(base)
    assert len(runs) == 1
    assert runs[0].scenario == "full"
    assert runs[0].test == "item1"
    assert runs[0].run == "r1"
    assert runs[0].path == run_dir.resolve()
