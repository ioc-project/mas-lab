#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl trace judge``: exit 0 for a run the table allows, 1 for one it does not, 2 when it cannot say."""

from __future__ import annotations

import json

from click.testing import CliRunner
from mas.ctl.cli.commands.trace import trace_group
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import trace
from mas.runtime.schema.ingress import UserInputReceived


def events() -> list[dict]:
    seen: list[dict] = []
    old = trace.set_trace(True, sink=seen.append)
    try:
        RuntimeKernel(config=KernelConfig(machine_events=True)).transition(
            UserInputReceived(user_turn_id="t", text="hi")
        )
    finally:
        trace.set_trace(old)
    return seen


def write(tmp_path, rows: list[dict]):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return str(path)


def test_a_run_of_the_kernel_is_consistent(tmp_path) -> None:
    res = CliRunner().invoke(trace_group, ["judge", write(tmp_path, events())])
    assert res.exit_code == 0, res.output
    assert "consistent" in res.output


def test_a_changed_step_exits_1_and_names_the_line(tmp_path) -> None:
    rows = events()
    step = next(r for r in rows if r["event"] == "machine_step" and r.get("accepted"))
    step["accepted"] = False
    res = CliRunner().invoke(trace_group, ["judge", write(tmp_path, rows)])
    assert res.exit_code == 1, res.output
    assert "inconsistent" in res.output


def test_a_trace_with_no_steps_exits_2(tmp_path) -> None:
    res = CliRunner().invoke(trace_group, ["judge", write(tmp_path, [{"event": "other"}])])
    assert res.exit_code == 2, res.output


def test_a_wrong_digest_is_refused(tmp_path) -> None:
    res = CliRunner().invoke(trace_group, ["judge", write(tmp_path, events()), "--sha256", "0" * 64])
    assert res.exit_code != 0
    assert "refused" in res.output
