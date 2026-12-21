#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""How much a step of the engine costs next to a hand-written one, and what a whole turn of machines costs.

``python -m mas.testkit.machines.bench`` prints the numbers. The tests (``test_machine_bench.py``) hold the engine to
a ratio of the hand-written step, not to a time, so they pass on a slow machine and fail on a slow engine.

The hand-written reference below is the activation step as it was written before the slot ran from its spec: a pure
function over two counters. It is the fastest way to write that machine in Python, which is what the engine is
measured against.
"""

from __future__ import annotations

import json
import time
import timeit
from collections.abc import Callable

from mas.runtime.machines.coupling import load_coupling
from mas.runtime.machines.spec import load

_EVENTS = ("start", "delegate", "answer", "finish")


def hand_step(turns: int, open_: int, event: str, limit: int | None = None) -> tuple[int, int, str]:
    """The activation machine written by hand: ``(turns, open, event, limit) -> (turns, open, output)``."""
    if event == "start":
        return turns + 1, open_, "begin" if not turns else "count"
    if event == "finish":
        if not turns:
            return turns, open_, "refuse"
        return turns - 1, open_, "drain" if turns == 1 and not open_ else "count"
    if event == "delegate":
        if limit is not None and open_ >= limit:
            return turns, open_, "refuse"
        return turns, open_ + 1, "wait"
    if not open_:
        return turns, open_, "refuse"
    return turns, open_ - 1, "resume" if open_ == 1 else "wait"


def _best(fn: Callable[[], object], number: int, repeat: int = 5) -> float:
    """Microseconds of CPU time for one call: the best of several runs. CPU time, not wall time, so a busy machine
    (many test processes sharing a few cores) does not count the time this process spent waiting for a core."""
    return min(timeit.repeat(fn, number=number, repeat=repeat, timer=time.process_time)) / number * 1e6


def step_cost(number: int = 100_000) -> dict[str, float]:
    """Microseconds for one step: the hand-written function, the engine's ``run`` and the pure ``step`` of the spec."""
    from mas.runtime.machines.spec import step

    spec = load("activation")
    state, no_limit = (1, 1), spec.params_for()
    from mas.runtime.machines import trace

    out = {
        "hand_written": _best(lambda: hand_step(1, 1, "answer"), number),
        "engine_run": _best(lambda: spec.run(state, "answer", no_limit), number),
        "engine_step": _best(lambda: step(spec, state, "answer"), number),
    }
    old = trace.set_trace(True, sink=lambda _event: None)  # the step event built and handed to a sink that drops it
    try:
        out["engine_run_traced"] = _best(lambda: spec.run(state, "answer", no_limit), max(number // 4, 1))
    finally:
        trace.set_trace(old)
    return out


def turn_cost(turns: int = 2_000) -> dict[str, float]:
    """Microseconds for one turn of a slot (start, a delegation and its answer, finish), by hand and by the engine."""
    spec = load("activation")
    no_limit = spec.params_for()

    def by_hand() -> None:
        t, o = 0, 0
        for _ in range(turns):
            for event in _EVENTS:
                t, o, _out = hand_step(t, o, event, 4)

    def by_engine() -> None:
        s = spec.initial()
        p = spec.params_for(limit=4)
        for _ in range(turns):
            for event in _EVENTS:
                s, _out, _ok = spec.run(s, event, p)

    host = load_coupling("host")

    def whole_host() -> None:
        net = host.network()
        net.feed("host_flow", "msg")
        for event in ("ctx", "llm_tool", "tool_result", "ctx", "llm_stop"):
            net.feed("dp_scheduler", event)

    del no_limit
    return {
        "slot_by_hand": _best(by_hand, 1, 5) / turns,
        "slot_by_engine": _best(by_engine, 1, 5) / turns,
        "host_turn_four_machines": _best(whole_host, 200),
    }


def _turn_events(kernel):  # noqa: ANN001, ANN202  (the three events of a turn; the id is the one the kernel handed out)
    from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived

    yield UserInputReceived(user_turn_id="t1", text="hi")
    yield CtxAssemblyComplete()
    yield EngineIoReturn(
        correlation_id=kernel.run.allocated_high, response_kind="MODEL_TEXT", next_step="STOP", text="ok"
    )


def kernel_turn_cost(turns: int = 300) -> dict[str, float]:
    """Microseconds for one whole react turn through the kernel with no model: the user's message, the context, and the
    model's answer (three events, a kernel built for each turn). This is the number a change of the kernel must not
    raise by more than a few microseconds; a real model call is milliseconds. ``react_turn_construct`` and
    ``react_turn_steps`` split it: building the kernel (the registry lookup of the pattern) and the three steps."""
    from mas.runtime.kernel.orchestrator import RuntimeKernel

    def turn() -> None:
        kernel = RuntimeKernel()
        for event in _turn_events(kernel):
            kernel.transition(event)

    def steps() -> float:
        kernels = [RuntimeKernel() for _ in range(turns)]
        start = timeit.default_timer()
        for kernel in kernels:
            for event in _turn_events(kernel):
                kernel.transition(event)
        return (timeit.default_timer() - start) / turns * 1e6

    return {
        "react_turn_fake_model": _best(turn, turns),
        "react_turn_construct": _best(RuntimeKernel, turns),
        "react_turn_steps": min(steps() for _ in range(5)),
    }


def report() -> dict[str, dict[str, float]]:
    return {"step_us": step_cost(), "turn_us": turn_cost(), "kernel_us": kernel_turn_cost()}


if __name__ == "__main__":
    print(json.dumps({k: {n: round(v, 3) for n, v in d.items()} for k, d in report().items()}, indent=1))
