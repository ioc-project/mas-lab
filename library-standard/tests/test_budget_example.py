#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The budget example runs over the signed, negotiated path and keeps the team's total."""

from __future__ import annotations

import asyncio
import runpy
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "run.py"


def test_the_budget_example_hands_a_slice_over_a_signed_negotiated_hop_and_refuses_a_replay() -> None:
    out = asyncio.run(runpy.run_path(str(EXAMPLE))["run"]())
    assert out["reply"] == "researching: look into it"
    assert (out["planner"], out["researcher"]) == (600, 300)  # the slice moved, 900 in all
    assert out["replay"] == "carried.untrusted"
    assert (out["planner_after_replay"], out["researcher_after_replay"], out["total"]) == (600, 300, 900)
