#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel turns OperatorSteerReceived into context assembly while RUNNING."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import CtxState, DpState, LifecycleState
from mas.runtime.machines.design_pattern.decision import Decision, Turn, Wait
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import RequestCtxAssembly
from mas.runtime.schema.ingress import LifecyclePause, OperatorSteerReceived


class _RecordingPattern(DesignPatternPlugin):
    plugin_id = "recording-steer"
    USES = frozenset({"steer.interrupt", "steer.redirect"})

    def __init__(self) -> None:
        self.steers: list[object] = []

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        return turn.data, Wait()

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        self.steers.append(event)
        return {**turn.data, "steered": len(self.steers)}


def _steer() -> OperatorSteerReceived:
    return OperatorSteerReceived(
        steer_id="steer-1",
        context_text="go via Lyon",
        source="peer",
        sender="planner",
        intent="steer",
    )


def test_steer_makes_the_context_peer_collect() -> None:
    plugin = _RecordingPattern()
    kernel = RuntimeKernel(plugin=plugin)
    kernel.q.peers = kernel.q.peers._replace(ctx=CtxState.COMMITTED)
    kernel.transition(_steer())
    assert kernel.q.ctx is CtxState.COLLECTING
    assert plugin.steers


def test_kernel_steer_asks_the_pattern_when_running() -> None:
    plugin = _RecordingPattern()
    kernel = RuntimeKernel(plugin=plugin)
    event = _steer()
    result = kernel.transition(event)
    assert plugin.steers == [event]
    assert kernel.q.dp is DpState.CTX_BUILD
    assert kernel.q.ctrl is LifecycleState.RUNNING
    assert isinstance(result.egress[-1], RequestCtxAssembly)
    assert result.egress[-1].collect_id == "steer-1"
    assert result.egress[-1].operator_context == "go via Lyon"


def test_the_data_a_steer_gives_is_the_data_of_the_pattern_and_the_context_is_collected_again() -> None:
    plugin = _RecordingPattern()
    kernel = RuntimeKernel(plugin=plugin)
    kernel.transition(_steer())
    assert kernel.q.dp_data == {"steered": 1}
    assert kernel.q.dp is DpState.CTX_BUILD


def test_kernel_steer_ignored_when_not_running() -> None:
    plugin = _RecordingPattern()
    kernel = RuntimeKernel(plugin=plugin)
    kernel.transition(LifecyclePause())
    assert kernel.q.ctrl is LifecycleState.PAUSED
    result = kernel.transition(_steer())
    assert plugin.steers == []
    assert kernel.q.ctrl is LifecycleState.PAUSED
    assert kernel.q.dp is DpState.IDLE
    assert not any(isinstance(item, RequestCtxAssembly) for item in result.egress)
