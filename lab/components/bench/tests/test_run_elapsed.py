#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run's elapsed_ms is its own time: the wait for a free slot is not counted."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from scaling_support import (
    isolate_lab_env,
    lab_ports,
    prepare_lab,
    results_rows,
    run_scaling_lab,
    stop_spawned_listeners,
)

RUN_S = 0.6


@pytest.fixture
def scaling_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolate_lab_env(monkeypatch, tmp_path)
    lab = prepare_lab(tmp_path)
    yield lab
    stop_spawned_listeners(*lab_ports(lab))


@pytest.mark.asyncio
async def test_elapsed_ms_does_not_count_the_wait_for_a_slot(
    scaling_lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills: elapsed_ms taken before the semaphore (a run that waited 1850 s reported 1850 s)."""
    from mas.lab.benchmark.schedule.run_batch import execute

    def slow_runner(_ctx):
        time.sleep(RUN_S)
        return SimpleNamespace(content="done", status="ok", metadata={})

    monkeypatch.setattr(execute, "invoke_runner", slow_runner)
    output_dir = await run_scaling_lab(scaling_lab, tmp_path, parallel=1, limit=3)
    elapsed = [float(row["elapsed_ms"]) for row in results_rows(output_dir)]
    assert len(elapsed) == 3
    # one slot: the third run waited for two others (about 1.2 s); its own time is about 0.6 s
    assert all(RUN_S * 1000 * 0.9 <= ms < RUN_S * 1000 * 1.8 for ms in elapsed), elapsed
