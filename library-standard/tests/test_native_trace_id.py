# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A native record keeps the ids that say which request and session it belongs to (docs/references/ids.md)."""

from __future__ import annotations

from mas.library.standard.lib.observability.native.emit_transition import project_transition
from mas.library.standard.lib.observability.native.transform import NativeObservabilityTransform, TransformContext
from mas.runtime.boundary.obs.transition import TransitionEvent

TRACE = "a" * 32


def _records(**fields):
    event = TransitionEvent(
        contract_id="tool",
        mealy_symbol="TOOL_CALL",
        phase="start",
        agent_id="planner",
        session_id="s1",
        correlation_id=1,
        boundary_kind="engine.io",
        attributes={"op": "TOOL_CALL", "tool_name": "lookup"},
        **fields,
    )
    return project_transition(
        event,
        transforms=[NativeObservabilityTransform()],
        ctx=TransformContext(agent_id="planner"),
        mas_id="app",
        session_id=event.session_id,
    )


def test_every_record_of_a_transition_carries_its_trace_id() -> None:
    records = _records(trace_id=TRACE)
    assert records
    assert {rec.get("trace_id") for rec in records} == {TRACE}


def test_every_record_of_a_transition_carries_its_session_id() -> None:
    assert {rec.get("session_id") for rec in _records(trace_id=TRACE)} == {"s1"}
