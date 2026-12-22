#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A steer is applied inside a turn (kernel-invariants#7): on an idle agent it starts one, in a turn it waits for the
next boundary, and the kernel says so with one ``machine_step`` row each."""

from __future__ import annotations

from typing import Any

import pytest
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import trace
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    OperatorSteerReceived,
    UserInputReceived,
)

pytestmark = pytest.mark.no_cassette


def _rows(run: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    old = trace.set_trace(True, sink=lambda e: seen.append(e) if e.get("machine") == "kernel" else None)
    try:
        run()
    finally:
        trace.set_trace(old if old else None)
    return seen


def test_a_steer_on_an_idle_agent_starts_a_turn_and_is_observed() -> None:
    kernel = RuntimeKernel()
    result: list[Any] = []
    rows = _rows(lambda: result.append(kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="go"))))
    assert [(r["input"], r["row"], r["reads"]) for r in rows] == [("steer", "steer.3", ["running", "idle", "none"])]
    assert result[0].egress  # the turn began: it asked for its context


def test_a_steer_during_a_turn_does_not_end_it_and_the_calls_in_flight_stay() -> None:
    """The steer is not a new turn: the context is built again, the call the turn waits on is still waited on, and the
    turn is the same one (the ``preempt`` mode of the control contract; ``replace`` is another input)."""
    kernel = RuntimeKernel()
    kernel.transition(UserInputReceived(user_turn_id="t1", text="go"))
    kernel.transition(CtxAssemblyComplete())
    waiting = list(kernel.q.calls.ids())
    assert waiting
    rows = _rows(lambda: kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="change")))
    assert [r["row"] for r in rows] == ["steer.4"]
    assert list(kernel.q.calls.ids()) == waiting  # nothing was dropped: the old turn is not closed
    assert kernel.q.dp.value == "CTX_BUILD"
    assert kernel.run.events == ()  # no row was written for it


def test_a_steer_during_a_turn_is_applied_at_the_next_boundary() -> None:
    kernel = RuntimeKernel()
    kernel.transition(UserInputReceived(user_turn_id="t1", text="go"))
    kernel.transition(CtxAssemblyComplete())
    cid = kernel.run.allocated_high
    rows = _rows(lambda: kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="change")))
    # in a turn it is not a start: the row is the one of a steer in a turn, and the call the turn waits on stays
    assert [(r["input"], r["row"]) for r in rows] == [("steer", "steer.4")]
    assert rows[0]["reads"][1] != "idle"
    kernel.transition(EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="done"))
