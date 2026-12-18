#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel takes only what a design pattern declared: an undeclared model call, tool call or steer is refused."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EgressSymbol, InvokeEngineIo, RaiseBoundaryError
from mas.runtime.schema.ingress import IngressSymbol, OperatorSteerReceived, UserInputReceived


class _Pattern(DesignPatternPlugin):
    plugin_id = "gate-test"
    USES = frozenset({"model.call", "tools.call", "steer.interrupt", "steer.redirect"})
    asks = "LLM_CALL"

    def __init__(self) -> None:
        self.steers: list[object] = []

    def handle_event(
        self, ctx: QProduct, run: RunLedger, event: IngressSymbol, *, config: KernelConfig
    ) -> list[EgressSymbol]:
        del run, event, config
        ctx.dp = DpState.EVALUATING
        return [InvokeEngineIo(op=self.asks, correlation_id=1)]

    def on_user_input(self, ctx: QProduct, event: object) -> DpState:
        del ctx, event
        return DpState.CTX_BUILD

    def on_context_complete(self, ctx: QProduct) -> tuple[DpState, None]:
        del ctx
        return DpState.EVALUATING, None

    def on_evaluate(self, ctx: QProduct) -> tuple[DpState, None]:
        del ctx
        return DpState.EVALUATING, None

    def on_steer(self, ctx: QProduct, event: object, *, config: object) -> DpState:
        del ctx, config
        self.steers.append(event)
        return DpState.CTX_BUILD


def _kernel(**uses: object) -> tuple[RuntimeKernel, _Pattern]:
    declared = uses.get("USES", _Pattern.USES)
    cls = type("P", (_Pattern,), {**uses, "SENDS_TOOL_CALLS": "tools.call" in declared})
    plugin = cls()
    return RuntimeKernel(plugin=plugin), plugin


def _steer() -> OperatorSteerReceived:
    return OperatorSteerReceived(steer_id="s", context_text="go", source="peer", sender="a", intent="steer")


def _input() -> UserInputReceived:
    return UserInputReceived(user_turn_id="u1", text="hi")


def _refused(result: object) -> bool:
    egress = result.egress  # type: ignore[attr-defined]
    return len(egress) == 1 and isinstance(egress[0], RaiseBoundaryError) and egress[0].code == "API_NOT_DECLARED"


@pytest.mark.parametrize("op, drop", [("LLM_CALL", "model.call"), ("TOOL_CALL", "tools.call")])
def test_a_call_the_pattern_did_not_declare_is_refused_and_the_step_is_undone(op: str, drop: str) -> None:
    kernel, plugin = _kernel(asks=op, USES=_Pattern.USES - {drop})
    before = kernel.q.dp
    result = kernel.transition(_input())
    assert _refused(result)
    assert kernel.q.dp is DpState.IDLE and before is DpState.IDLE
    assert plugin.steers == []


def test_a_declared_call_goes_through() -> None:
    kernel, _ = _kernel()
    result = kernel.transition(_input())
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
