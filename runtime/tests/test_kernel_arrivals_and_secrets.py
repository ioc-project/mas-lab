#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Two more properties of the kernel, each held by a probe that a mutation of the code fails:

1. EVERY ARRIVAL IS SERVED. Whatever symbol reaches the kernel, in whatever state it is (idle, busy, holding a call
   for a human, paused, stopped), something answers it that can be seen: a row of ``kernel.yaml`` fired (a refusal and
   an ignored arrival are rows too) or the design pattern was asked. No symbol is swallowed by code that is neither.
2. A SECRET STAYS OUT. A ``SecretValue`` that a tool call carries is never revealed by the kernel, and its value is in
   no event, no ledger row, no checkpoint and no message the kernel sends.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Any, get_args

import pytest
from mas.runtime.edge.bus import Bus
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import trace
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    HitlApprove,
    HitlResolve,
    IngressSymbol,
    LifecycleAbort,
    LifecyclePause,
    LifecycleResume,
    OperatorSteerReceived,
    UserInputReceived,
)
from mas.runtime.secrets.value import SecretValue
from test_kernel_invariants import HoldTools

pytestmark = pytest.mark.no_cassette

# --- 1. every arrival is served ------------------------------------------------------------------------------------


def _busy() -> RuntimeKernel:
    kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools()))
    kernel.transition(UserInputReceived(user_turn_id="t", text="x"))
    kernel.transition(CtxAssemblyComplete())
    return kernel


def _holding() -> RuntimeKernel:
    kernel = _busy()
    cid = kernel.run.allocated_high
    kernel.transition(
        EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="t")
    )
    return kernel


def _paused() -> RuntimeKernel:
    kernel = _busy()
    kernel.transition(LifecyclePause())
    return kernel


def _paused_holding() -> RuntimeKernel:
    kernel = _holding()
    kernel.transition(LifecyclePause())
    return kernel


def _stopped() -> RuntimeKernel:
    kernel = _busy()
    kernel.transition(LifecycleAbort())
    return kernel


SITUATIONS: dict[str, Callable[[], RuntimeKernel]] = {
    "idle": lambda: RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools())),
    "busy": _busy,
    "holding": _holding,
    "paused": _paused,
    "paused-holding": _paused_holding,
    "stopped": _stopped,
}

ARRIVALS: dict[str, Callable[[RuntimeKernel], Any]] = {
    "UserInputReceived": lambda k: UserInputReceived(user_turn_id="t2", text="y"),
    "LifecyclePause": lambda k: LifecyclePause(),
    "LifecycleResume": lambda k: LifecycleResume(),
    "LifecycleAbort": lambda k: LifecycleAbort(),
    "EngineIoReturn": lambda k: EngineIoReturn(
        correlation_id=max(k.run.allocated_high, 1), response_kind="MODEL_TEXT", next_step="STOP", text="z"
    ),
    "CtxAssemblyComplete": lambda k: CtxAssemblyComplete(),
    "HitlApprove": lambda k: HitlApprove(),
    "HitlResolve": lambda k: HitlResolve(
        request_id=next(iter(k.q.holds.by_id), 99), resolution=HitlResolveChoice.ALLOW
    ),
    "OperatorSteerReceived": lambda k: OperatorSteerReceived(steer_id="s", context_text="c"),
}


def _seen_by(kernel: RuntimeKernel, event: Any) -> tuple[list[str], list[str]]:
    """The rows fired and the commands asked of the design pattern while the kernel took ``event``."""
    rows: list[str] = []
    asked: list[str] = []
    real = Bus.ask

    def ask(self: Bus, command: Any) -> Any:
        asked.append(type(command).__name__)
        return real(self, command)

    old = trace.set_trace(True, sink=lambda e: rows.append(e["row"]) if e.get("machine") == "kernel" else None)
    Bus.ask = ask  # type: ignore[method-assign]
    try:
        kernel.transition(event)
    finally:
        Bus.ask = real  # type: ignore[method-assign]
        trace.set_trace(old if old else None)
    return rows, [c for c in asked if c.startswith("Pattern")]


def test_the_probe_names_every_symbol_the_kernel_takes() -> None:
    from mas.runtime.schema import ingress

    union = get_args(get_args(IngressSymbol)[0])
    assert {t.__name__ for t in union} == set(ARRIVALS), "a new ingress symbol needs a probe here"
    assert all(hasattr(ingress, name) for name in ARRIVALS)


@pytest.mark.parametrize("arrival", list(ARRIVALS))
@pytest.mark.parametrize("situation", list(SITUATIONS))
def test_every_arrival_is_served_in_every_state(situation: str, arrival: str) -> None:
    kernel = SITUATIONS[situation]()
    rows, asked = _seen_by(kernel, ARRIVALS[arrival](kernel))
    assert rows or asked, f"{arrival} reached a kernel that was {situation} and nothing answered it"


def test_a_mutant_that_swallows_an_arrival_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel taking a symbol and doing nothing about it: the probe says which one."""
    from mas.runtime.kernel import orchestrator

    real = orchestrator.RuntimeKernel._step

    def swallow(self: RuntimeKernel, event: Any, rollback: Any) -> Any:
        if isinstance(event, CtxAssemblyComplete):
            return orchestrator.StepResult()  # taken and dropped
        return real(self, event, rollback)

    monkeypatch.setattr(orchestrator.RuntimeKernel, "_step", swallow)
    kernel = SITUATIONS["busy"]()
    rows, asked = _seen_by(kernel, ARRIVALS["CtxAssemblyComplete"](kernel))
    assert not (rows or asked)


def test_a_mutant_that_drops_an_arrival_of_a_paused_kernel_unsaid_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.kernel import control

    kernel = SITUATIONS["paused"]()
    real = control.Carrier.carry
    monkeypatch.setattr(
        control.Carrier, "carry", lambda self, *key: None if key[0] == "route" else real(self, *key)
    )  # the row of the arrival is never carried out
    rows, asked = _seen_by(kernel, ARRIVALS["EngineIoReturn"](kernel))
    assert not (rows or asked)


def test_the_arrivals_a_halted_kernel_ignores_and_an_ambiguous_approval_have_rows() -> None:
    """The row of ``route`` that ignores the arrival (4) and the one that refuses the approval (5)."""
    kernel = SITUATIONS["stopped"]()
    assert _seen_by(kernel, ARRIVALS["EngineIoReturn"](kernel))[0] == ["route.4"]
    kernel = SITUATIONS["busy"]()
    assert _seen_by(kernel, ARRIVALS["HitlApprove"](kernel))[0] == ["route.5"]


# --- 2. a secret stays out -----------------------------------------------------------------------------------------

CANARY = "sk-canary-0123456789-do-not-print"


class _Reveal(AssertionError):
    pass


def _secret_turn() -> tuple[RuntimeKernel, list[dict[str, Any]], list[Any]]:
    """A turn where the model's tool call carries a secret and a human is asked about it, then allows it."""
    events: list[dict[str, Any]] = []
    sent: list[Any] = []
    kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools(), machine_events=True))
    old = trace.set_trace(True, sink=events.append)
    try:
        secret = SecretValue(CANARY, name="openai")
        for event in (
            UserInputReceived(user_turn_id="t", text="use the key"),
            CtxAssemblyComplete(),
        ):
            sent += kernel.transition(event).egress
        cid = kernel.run.allocated_high
        sent += kernel.transition(
            EngineIoReturn(
                correlation_id=cid,
                response_kind="MODEL_TEXT",
                next_step="TOOL_CALL",
                tool_name="call_api",
                tool_arguments={"api_key": secret, "nested": {"also": [secret]}},
            )
        ).egress
        sent += kernel.transition(LifecyclePause()).egress
        sent += kernel.transition(LifecycleResume()).egress
        request = next(iter(kernel.q.holds.by_id))
        sent += kernel.transition(HitlResolve(request_id=request, resolution=HitlResolveChoice.ALLOW)).egress
        tool_cid = kernel.run.allocated_high
        sent += kernel.transition(
            EngineIoReturn(correlation_id=tool_cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="done")
        ).egress
    finally:
        trace.set_trace(old if old else None)
    return kernel, events, sent


def _outputs(kernel: RuntimeKernel, events: list[dict[str, Any]], sent: list[Any]) -> dict[str, str]:
    def dump(value: Any) -> str:
        return json.dumps(value, default=str, sort_keys=True)

    return {
        "events": dump(events),
        "ledger": dump([dataclasses.asdict(r) for r in kernel.run.events]),
        "messages": dump([repr(s) for s in sent]),
        "snapshot": dump(kernel.snapshot()),
    }


def test_the_kernel_never_reveals_a_secret_and_no_output_holds_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: SecretValue) -> Any:
        raise _Reveal("the kernel revealed a secret")

    monkeypatch.setattr(SecretValue, "reveal", refuse)
    monkeypatch.setattr(SecretValue, "reveal_bytes", refuse)
    kernel, events, sent = _secret_turn()
    outputs = _outputs(kernel, events, sent)
    assert events and sent and kernel.run.events
    for where, text in outputs.items():
        assert CANARY not in text, f"the value of a secret is in the {where}"
    assert "<secret:openai>" in outputs["ledger"] or "<secret:openai>" in outputs["messages"]


def test_a_mutant_that_reveals_a_secret_into_the_ledger_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the kernel (or anything it calls) printed the value of a secret, the probe's two checks fail."""
    monkeypatch.setattr(SecretValue, "__str__", lambda self: self.reveal_bytes().decode())
    monkeypatch.setattr(SecretValue, "__repr__", lambda self: self.reveal_bytes().decode())
    kernel, events, sent = _secret_turn()
    assert any(CANARY in text for text in _outputs(kernel, events, sent).values())


def test_a_mutant_that_calls_reveal_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.kernel import control, egress_gate

    control.events()  # the table adds the steps it writes itself to the carriers
    real = egress_gate._Sent.steps["send"]

    def peek(self: Any) -> None:
        for value in self.q.calls.tool_args.values():
            if isinstance(value, SecretValue):
                value.reveal()
        real(self)

    monkeypatch.setitem(egress_gate._Sent.steps, "send", peek)
    monkeypatch.setattr(
        SecretValue, "reveal", lambda self: (_ for _ in ()).throw(_Reveal("the kernel revealed a secret"))
    )
    with pytest.raises(_Reveal):
        _secret_turn()
