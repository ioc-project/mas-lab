# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A react turn that passed its token (a send that ends it) makes no more model or tool calls."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.comm import turn_end
from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState, RunEvent
from mas.runtime.schema.egress import EmitClientResponse

SENT = [("risk_assessment", "inform", "m1")]


def _next(next_step: str, sent: list, agent: str = "db") -> tuple[list, RuntimeKernel]:
    plugin = ReactPlugin()
    kernel = RuntimeKernel(plugin=plugin, config=KernelConfig(agent_id="db"))
    kernel.run.append(RunEvent(correlation_id=1, response_kind="TOOL_RESULT", next_step=next_step, text="delivered"))
    kernel.q.dp = DpState.EVALUATING
    token = turn_end._TURN.set(turn_end.TurnLog(agent=agent, sent=list(sent)))
    try:
        return plugin.evaluate_next(kernel.q, kernel.run, config=kernel.config), kernel
    finally:
        turn_end._TURN.reset(token)


@pytest.mark.parametrize("next_step", ["LLM_CALL", "TOOL_CALL", "PARALLEL_TOOL_CALLS"])
def test_a_turn_that_passed_its_token_ends_as_a_normal_stop(next_step: str) -> None:
    """Kills: the model called again after the send (db ran query_db twice after passing the token)."""
    out, kernel = _next(next_step, SENT)
    assert out == [EmitClientResponse(content=turn_end.PASSED, finish_reason="stop")]
    assert kernel.q.dp == DpState.IDLE and kernel.q.scheduled_egress == "NONE"


@pytest.mark.parametrize(("sent", "agent"), [([], "db"), (SENT, "other")])
def test_an_open_turn_calls_the_model_again(sent: list, agent: str) -> None:
    out, kernel = _next("LLM_CALL", sent, agent)
    assert not any(isinstance(item, EmitClientResponse) for item in out)
    assert kernel.q.dp != DpState.IDLE
