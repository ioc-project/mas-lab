#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every step taken from a spec can be observed: one value-free event for each, nothing built when nobody listens."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import spec, trace
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived


@pytest.fixture
def events():
    got: list[dict] = []
    old = trace.set_trace(True, sink=got.append)
    yield got
    trace.set_trace(old)


def test_nothing_listens_unless_the_spec_asks_for_it() -> None:
    old = trace.set_trace(False)
    try:
        assert spec._observer is None
        RuntimeKernel(config=KernelConfig())
        assert spec._observer is None
    finally:
        trace.set_trace(old)


def test_a_kernel_built_from_a_spec_that_asks_observes_the_machines_it_names() -> None:
    old = trace.set_trace(False)
    got: list[dict] = []
    try:
        RuntimeKernel(config=KernelConfig(machine_events=("activation",)))
        trace._sink = got.append
        spec.load("timer_inbox").run(("off", "off"), "arm_a")
        spec.load("activation").run((0, 0), "start", spec.load("activation").params_for(limit=2))
        assert [e["machine"] for e in got] == ["activation"]
        RuntimeKernel(config=KernelConfig(machine_events=True))
        spec.load("timer_inbox").run(("off", "off"), "arm_a")
        assert [e["machine"] for e in got if e["event"] == "machine_step"] == ["activation", "timer_inbox"]
    finally:
        trace.set_trace(old)


def test_a_step_is_one_event_with_the_machine_the_input_the_states_and_the_output(events) -> None:
    activation = spec.load("activation")
    state, out, _ = activation.run((1, 0), "delegate", activation.params_for(limit=2))
    assert events == [
        {
            "event": "machine_step",
            "machine": "activation",
            "input": "delegate",
            "before": {"turns": 1, "open": 0},
            "after": {"turns": 1, "open": 1},
            "out": "wait",
            "accepted": True,
            "cause": "",
            "instance": "",
        }
    ]
    assert (state, out) == ((1, 1), "wait")


def test_a_refused_step_is_an_event_too(events) -> None:
    activation = spec.load("activation")
    activation.run((0, 0), "finish")
    assert [(e["input"], e["out"], e["accepted"]) for e in events] == [("finish", "refuse", False)]


def test_an_event_holds_the_variables_of_the_machine_and_no_text(events) -> None:
    kernel = RuntimeKernel(config=KernelConfig(machine_events=True))
    secret = "the-text-of-a-message-nobody-may-read"
    kernel.transition(UserInputReceived(user_turn_id="t1", text=secret))
    kernel.transition(CtxAssemblyComplete())
    assert secret not in repr(events)
    events = [e for e in events if e["event"] == "machine_step"]  # the run also says which tables it loaded
    assert events
    assert {e["machine"] for e in events} == {"dp_scheduler", "kernel"}  # the rows of the kernel table are steps too
    events = [e for e in events if e["machine"] != "kernel"]
    assert [e["cause"] for e in events] == ["UserInputReceived", "CtxAssemblyComplete"]
    for event in events:
        assert set(event) == {
            "event",
            "machine",
            "input",
            "before",
            "after",
            "out",
            "accepted",
            "cause",
            "instance",
        }


def test_the_event_goes_through_the_event_stream_when_no_sink_takes_it(monkeypatch) -> None:
    from mas.runtime.contracts import events as event_stream

    seen: list[dict] = []
    monkeypatch.setattr(event_stream, "publish_event", seen.append)
    monkeypatch.setattr(event_stream, "emit_to_channel", lambda _e: None)
    old = trace.set_trace(True)
    try:
        spec.load("timer_inbox").run(("off", "off"), "arm_a")
    finally:
        trace.set_trace(old)
    assert [(e["event"], e["machine"], e["out"]) for e in seen] == [("machine_step", "timer_inbox", "armed")]


def test_a_listener_that_fails_does_not_stop_the_step() -> None:
    def broken(_event):
        raise RuntimeError("no disk")

    old = trace.set_trace(True, sink=broken)
    try:
        state, out, _ = spec.load("timer_inbox").run(("off", "off"), "arm_a")
    finally:
        trace.set_trace(old)
    assert (state, out) == (("armed", "off"), "armed")
