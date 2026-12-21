#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel takes only what a design pattern declared: an undeclared model call, tool call or steer is refused."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState, LifecycleState
from mas.runtime.machines.design_pattern.decision import CallModel, CallTool, Decision, Turn
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import InvokeEngineIo, RaiseBoundaryError
from mas.runtime.schema.ingress import CtxAssemblyComplete, OperatorSteerReceived, UserInputReceived


class _Pattern(DesignPatternPlugin):
    plugin_id = "gate-test"
    USES = frozenset({"model.call", "tools.call", "steer.interrupt", "steer.redirect"})
    asks: Any = CallModel()

    def __init__(self) -> None:
        self.steers: list[object] = []

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return turn.data

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        return turn.data, self.asks

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        self.steers.append(event)
        return turn.data


def _kernel(**uses: object) -> tuple[RuntimeKernel, _Pattern]:
    declared = uses.get("USES", _Pattern.USES)
    cls = type("P", (_Pattern,), {**uses, "SENDS_TOOL_CALLS": "tools.call" in declared})
    plugin = cls()
    return RuntimeKernel(plugin=plugin), plugin


def _steer() -> OperatorSteerReceived:
    return OperatorSteerReceived(steer_id="s", context_text="go", source="peer", sender="a", intent="steer")


def _input() -> UserInputReceived:
    return UserInputReceived(user_turn_id="u1", text="hi")


def _asks(kernel: RuntimeKernel) -> Any:
    """A user input and its context: the step in which the pattern decides."""
    kernel.transition(_input())
    return kernel.transition(CtxAssemblyComplete())


def _refused(result: object) -> bool:
    egress = result.egress  # type: ignore[attr-defined]
    return len(egress) == 1 and isinstance(egress[0], RaiseBoundaryError) and egress[0].code == "API_NOT_DECLARED"


@pytest.mark.parametrize(
    "ask, drop", [(CallModel(), "model.call"), (CallTool(name="t"), "tools.call")], ids=["model", "tool"]
)
def test_a_call_the_pattern_did_not_declare_is_refused_and_the_step_is_undone(ask: Any, drop: str) -> None:
    kernel, plugin = _kernel(asks=ask, USES=_Pattern.USES - {drop})
    result = _asks(kernel)
    assert _refused(result)
    assert kernel.q.dp is DpState.IDLE
    assert plugin.steers == []


def test_a_declared_call_goes_through() -> None:
    kernel, _ = _kernel()
    result = _asks(kernel)
    assert not _refused(result)
    assert isinstance(result.egress[0], InvokeEngineIo)


def test_a_steer_the_pattern_did_not_declare_is_refused_before_it_sees_it() -> None:
    kernel, plugin = _kernel(USES=frozenset({"model.call"}))
    assert kernel.q.ctrl is LifecycleState.RUNNING
    assert _refused(kernel.transition(_steer()))
    assert plugin.steers == []


def test_a_steer_in_the_middle_of_a_turn_needs_redirect() -> None:
    kernel, plugin = _kernel(USES=frozenset({"model.call", "steer.interrupt"}))
    kernel.q.dp = DpState.EVALUATING
    assert _refused(kernel.transition(_steer()))
    assert plugin.steers == []


def test_a_pattern_set_later_gets_its_own_gate() -> None:
    kernel, _ = _kernel()
    first = kernel._pattern_gate()
    assert kernel._pattern_gate() is first
    kernel.plugin = _Pattern()
    assert kernel._pattern_gate() is not first
