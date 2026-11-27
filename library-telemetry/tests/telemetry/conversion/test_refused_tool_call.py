#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A tool call that governance refuses is an ERROR ToolCall span carrying the decision and the reason."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.telemetry.conversion.replay import replay_events_file


def _convert(tmp_path: Path, events: list[dict], **kw) -> list[dict]:
    src, out = tmp_path / "events.jsonl", tmp_path / "spans.jsonl"
    src.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    replay_events_file(src, out, service_name="svc", app_name="app", converter_profile="raw", **kw)
    return [json.loads(line) for line in out.read_text().splitlines() if line.strip()]


def _run(tmp_path: Path) -> list[dict]:
    def ev(kind: str, call: str, ts: float, parent: str = "", **kw) -> dict:
        row = {"agent_id": "desk", "session_id": "s1", "kind": kind, "call_id": call, "timestamp": ts}
        return {**row, **({"parent_call_id": parent} if parent else {}), **kw}

    events = [
        ev("mas_call_start", "run", 1.0),
        ev("agent_call_start", "a1", 1.1, "run"),
        ev(
            "governance_decision",
            "t1",
            1.2,
            "a1",
            hook="egress",
            decision="BLOCK",
            reason="credential_revoked",
            policy_name="gov_identity_gate",
        ),
        # the call never started: the gate refused it first
        ev("tool_call_end", "t1", 1.3, "a1", tool_name="get_fares", output="GOV_BLOCK", status="error"),
        ev("tool_call_start", "t2", 1.4, "a1", tool_name="get_fares"),
        ev("tool_call_end", "t2", 1.5, "a1", tool_name="get_fares", output="24"),
        ev("agent_call_end", "a1", 1.6, "run"),
        ev("mas_call_end", "run", 1.7),
    ]
    return _convert(tmp_path, events)


def test_a_refused_call_is_an_error_tool_span_with_the_decision_and_reason(tmp_path: Path) -> None:
    tools = [s for s in _run(tmp_path) if s["name"] == "ToolCall"]
    assert len(tools) == 2
    refused = next(s for s in tools if s["attributes"].get("mas.call.id") == "t1")
    assert refused["status"]["status_code"] == "ERROR"
    attrs = refused["attributes"]
    assert attrs["mas.governance.decision_type"] == "BLOCK"
    assert attrs["mas.governance.reason"] == "credential_revoked"
    assert attrs["mas.governance.policy_name"] == "gov_identity_gate"
    assert attrs["mas.tool.name"] == "get_fares" and attrs["mas.status"] == "error"
    ok = next(s for s in tools if s["attributes"].get("mas.call.id") == "t2")
    assert ok["status"]["status_code"] != "ERROR"


def test_a_governance_layer_off_still_shows_the_refusal(tmp_path: Path) -> None:
    spans = _run(tmp_path)
    assert "GovernanceEvent" not in {s["name"] for s in spans}  # the layer stays opt-in
    assert sum(s["status"]["status_code"] == "ERROR" for s in spans) == 1
