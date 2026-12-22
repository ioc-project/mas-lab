#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The job summary of ``certify-all``: what violated, what did not run, what could not be built."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "ci_certify_summary", Path(__file__).resolve().parents[1] / "scripts" / "ci_certify_summary.py"
)
assert _spec and _spec.loader
summary_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(summary_mod)


def test_a_clean_report_says_none_four_times() -> None:
    text = summary_mod.summary({"certified": [1, 2], "failed": [], "unchecked": [], "uncertifiable": []})
    assert "2 certified" in text and text.count("None.") == 4


def test_violated_unchecked_and_unbuildable_plugins_are_listed() -> None:
    report = {
        "certified": [],
        "failed": [{"kind": "codec", "plugin": "x", "invariant": "CO-01", "detail": "differs"}],
        "unchecked": [{"kind": "step", "plugin": "y", "invariant": "ST-15", "detail": "needs input"}],
        "vacuous": [{"kind": "design_pattern", "plugin": "*", "invariant": "DP-29", "detail": "no plugin runs it"}],
        "uncertifiable": [{"kind": "agent_comm", "plugin": "z", "why": "no mesh"}],
    }
    text = summary_mod.summary(report)
    for needle in ("CO-01", "differs", "ST-15", "needs input", "DP-29", "no plugin runs it", "no mesh"):
        assert needle in text
    assert "None." not in text
