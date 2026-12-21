#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Converter / replay behaviour — requires the OTel SDK."""

from __future__ import annotations

import json


def test_span_tree_and_names(spans):
    # Default layers = structure + execution + semantic + trajectory (governance OFF).
    names = sorted(s["name"] for s in spans)
    assert "TaskCall" in names
    assert "AgentCall" in names
    assert "LLMCall" in names
    assert "ToolCall" in names
    assert "MemoryCall" in names
    assert "GovernanceEvent" not in names  # governance layer off by default


def test_exactly_one_root(spans):
    roots = [s for s in spans if not s.get("parent_id")]
    assert len(roots) == 1
    assert roots[0]["name"] == "root"
    task = next(s for s in spans if s["name"] == "TaskCall")
    assert task["parent_id"] == roots[0]["context"]["span_id"]


def test_call_ids_and_parent_linking(spans):
    by_call = {s["attributes"].get("mas.call.id"): s for s in spans}
    assert {"run", "a1", "l1", "t1"} <= set(by_call)
    # a1's parent span is the TaskCall (run)
    a1 = by_call["a1"]
    run = by_call["run"]
    assert a1["parent_id"] == run["context"]["span_id"]


def test_llm_tokens_and_response(spans):
    llm = next(s for s in spans if s["name"] == "LLMCall")
    a = llm["attributes"]
    assert a["metrics.token.total"] == 15
    assert a["metrics.token.input"] == 10
    assert "here is the plan" in a["mas.llm.response"]


def test_app_name_overlay(spans):
    for s in spans:
        assert s["attributes"].get("application_id") == "test-app"
        assert s["attributes"].get("session.name") == "test-app"


def test_governance_layer_off_by_default(tmp_path, events_path):
    from mas.library.telemetry.conversion.replay import replay_events_file

    out = tmp_path / "no_gov.jsonl"
    # governance defaults OFF → the governance_checked point span is suppressed
    replay_events_file(events_path, out, service_name="s", app_name="a", converter_profile="raw")
    spans = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    assert not any(s["name"] == "GovernanceEvent" for s in spans)


def test_deterministic_replay(tmp_path, events_path):
    from mas.library.telemetry.conversion.replay import replay_events_file

    a = tmp_path / "a.jsonl"
    b = tmp_path / "b.jsonl"
    replay_events_file(events_path, a, service_name="mas-runtime", app_name="x")
    replay_events_file(events_path, b, service_name="mas-runtime", app_name="x")
    assert a.read_text() == b.read_text()


def test_sdk_unavailable_error_is_typed():
    # Construction failure path is covered indirectly; assert the class exists.
    from mas.library.telemetry.exceptions import (
        ConversionError,
        OtelSdkUnavailableError,
    )

    assert issubclass(OtelSdkUnavailableError, ConversionError)


def test_spans_carry_the_comm_trace_id_of_the_request(tmp_path, events_path):
    from mas.library.telemetry.conversion.replay import replay_events_file

    trace = "0af7651916cd43dd8448eb211c80319c"
    stamped = tmp_path / "stamped.jsonl"
    rows = [json.loads(line) for line in events_path.read_text().splitlines() if line.strip()]
    stamped.write_text("\n".join(json.dumps({**row, "trace_id": trace}) for row in rows))
    out = tmp_path / "out.jsonl"
    replay_events_file(stamped, out, service_name="s", app_name="a", converter_profile="raw")
    spans = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    assert any(s["attributes"].get("mas.trace_id") == trace for s in spans)

    cause = "b7ad6b7169203331"
    caused = tmp_path / "caused.jsonl"
    caused.write_text("\n".join(json.dumps({**row, "trace_id": trace, "parent_span_id": cause}) for row in rows))
    out2 = tmp_path / "out2.jsonl"
    replay_events_file(caused, out2, service_name="s", app_name="a", converter_profile="raw")
    spans = [json.loads(line) for line in out2.read_text().splitlines() if line.strip()]
    assert any(s["attributes"].get("mas.parent_span_id") == cause for s in spans)


def test_an_event_without_a_call_id_gets_one_from_its_correlation_id():
    from mas.library.telemetry.conversion.converter import MasOtelConverter as C

    assert C.require_call_id({"correlation_id": 7}) == C.require_call_id({"correlation_id": 7}) == "call-7"
