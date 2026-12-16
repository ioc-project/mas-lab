#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab telemetry show`` prints the maximum consumption of a run from its sys_stats records."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from mas.lab.cli.commands.telemetry.show import show_cmd


def _trace(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def test_summary_shows_the_maximum_of_each_resource(tmp_path: Path) -> None:
    path = _trace(
        tmp_path,
        [
            {"kind": "execution_start", "agent_id": "a"},
            {
                "kind": "sys_stats",
                "stats": {"rss_peak_mb": 120.5, "cpu_s": 3.0, "children_rss_peak_mb": 40, "children_cpu_s": 1},
            },
            {"kind": "sys_stats", "stats": {"rss_peak_mb": 200.25, "cpu_s": 2.0}},
        ],
    )
    out = CliRunner().invoke(show_cmd, [str(path)]).output
    assert "Resources (maximum over the run):" in out
    assert "200.25 MB" in out and "3.00 s" in out and "40.00 MB" in out


def test_a_trace_without_sys_stats_has_no_resources_section(tmp_path: Path) -> None:
    out = CliRunner().invoke(show_cmd, [str(_trace(tmp_path, [{"kind": "execution_start"}]))]).output
    assert "Resources" not in out and "Trace truncated" not in out


def test_summary_says_when_the_trace_was_cut(tmp_path: Path) -> None:
    path = _trace(
        tmp_path,
        [{"kind": "trace_truncated", "reason": "trace_max_bytes", "max_bytes": 1000, "dropped": 7}],
    )
    out = CliRunner().invoke(show_cmd, [str(path)]).output
    assert "Trace truncated: trace_max_bytes (max_bytes=1000, 7 record(s) dropped)" in out
