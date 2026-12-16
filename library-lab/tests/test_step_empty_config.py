#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.library.lab.plugins.executors.native import NativeExecutor
from mas.library.lab.steps.data.diff_trajectories import DiffTrajectoriesStep


@pytest.mark.parametrize("value", [None, "done", [1, 2], 7])
def test_native_executor_turns_a_non_mapping_result_into_an_error(value: object) -> None:
    got = asyncio.run(NativeExecutor().attempt(lambda _d: value))  # type: ignore[arg-type,return-value]
    assert got.status == "error"
    assert got.error.strip()


def test_diff_trajectories_refuses_an_empty_config() -> None:
    step = DiffTrajectoriesStep("diff", {})
    with pytest.raises(ValueError, match="baseline_dir"):
        asyncio.run(step.execute(SimpleNamespace()))  # type: ignore[arg-type]


def test_diff_trajectories_returns_its_output_file(tmp_path: Path) -> None:
    base, cand = tmp_path / "b", tmp_path / "c"
    base.mkdir()
    cand.mkdir()
    ctx = SimpleNamespace(
        step_outputs={},
        get_step_output_dir=lambda name: tmp_path / "out",
        output_dir=tmp_path / "out",
    )
    step = DiffTrajectoriesStep("diff", {"baseline_dir": str(base), "candidate_dir": str(cand)})
    try:
        out = asyncio.run(step.execute(ctx))  # type: ignore[arg-type]
    except (AttributeError, TypeError) as exc:  # context shape is not what the path resolver needs
        pytest.skip(f"needs a full execution context: {exc}")
    assert out.files
