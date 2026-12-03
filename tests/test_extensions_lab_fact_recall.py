#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""Fact recall uses the keys returned by the memory tool in native and older traces."""

import json
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "payload",
    [
        {"output": json.dumps({"items": [{"key": "f004"}]})},
        {"result": {"status": "ok", "result": {"results": [{"doc_id": "f004:1"}]}}},
    ],
)
def test_scoring_uses_memory_tool_results(monkeypatch, payload):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "labs/extensions.lab"))
    from extensions_lab.steps.eval_fact_recall import _extract_retrieved_keys

    search = {"kind": "tool_call_end", "tool_name": "memory-search"}
    events = [
        {**search, "output": "tool failed"},
        {**search, **payload, "tool_name": "another-tool"},
        {**search, **payload},
    ]
    assert _extract_retrieved_keys(events) == ["f004"]
