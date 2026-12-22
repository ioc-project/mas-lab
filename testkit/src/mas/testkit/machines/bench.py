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
from typing import Any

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


def driver_turn_cost(turns: int = 200) -> dict[str, float]:
    """Microseconds for one whole turn through the driver (the loop, its observers and executors, a simulated engine):
    what the loop adds to ``react_turn_fake_model``. The loop is held to a few microseconds of it."""
    from mas.runtime.driver.instance import RuntimeInstance
    from mas.runtime.driver.simulated import SimulatedEngine

    def turn_by_driver() -> float:
        inst = RuntimeInstance.from_parts(engine=SimulatedEngine())
        inst.capture_session_baseline()
        start = timeit.default_timer()
        for _ in range(turns):
            inst.run_user_text("hi")
        return (timeit.default_timer() - start) / turns * 1e6

    return {"driver_turn_fake_model": min(turn_by_driver() for _ in range(5))}


def python_unit_us() -> float:
    """CPU microseconds of one fixed piece of async Python (60 nested coroutine calls that build small dicts), measured
    the same way as the calls it is compared with. It is the machine's own speed: a bound written in these units holds
    on a slow or shared runner and still catches a step that became slow."""
    import asyncio

    async def leaf(x: int) -> dict[str, Any]:
        return {"a": x, "b": (x, x)}

    async def mid(x: int) -> dict[str, Any]:
        r = await leaf(x)
        return dict(r, c=len(r))

    async def unit() -> None:
        for i in range(60):
            await mid(i)

    async def many() -> None:
        for _ in range(100):
            await unit()

    loop = asyncio.new_event_loop()
    try:
        return (
            min(timeit.repeat(lambda: loop.run_until_complete(many()), number=1, repeat=5, timer=time.process_time))
            / 100
            * 1e6
        )
    finally:
        loop.close()


def pipeline_call_cost(calls: int = 3_000) -> dict[str, float]:
    """Microseconds for one call through route stage, retry and circuit breaker over a leaf that answers, without and
    with the ``fallback`` layer above: ``pipeline_call_fake`` is the first, ``pipeline_call_fallback_extra`` what the
    fallback layer adds on a success (a coroutine frame, one announced call and the fallback table started).
    ``python_unit_us`` is the speed of this machine in the same terms (see :func:`python_unit_us`)."""
    import asyncio

    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer
    from mas.library.standard.plugins.layers.fallback import FallbackLayer
    from mas.library.standard.plugins.layers.retry import RetryLayer
    from mas.library.standard.plugins.routing.route_table import StandardRouteTable
    from mas.runtime.contracts.provider_directory import Listing
    from mas.runtime.layers.call import CALL, Call, announce
    from mas.runtime.layers.route_stage import RouteStage
    from mas.runtime.schema.egress import InvokeEngineIo
    from mas.runtime.schema.ingress import EngineIoReturn

    class Leaf:
        async def ainvoke(self, io):  # noqa: ANN001, ANN202
            return EngineIoReturn(correlation_id=io.correlation_id, text="ok")

    index = StandardRouteTable().build([Listing("a", "llm", ("m",)), Listing("b", "llm", ("m",), priority=1)])
    stage = RouteStage(lambda: index, {("llm", "a"): Leaf(), ("llm", "b"): Leaf()})
    stacked = CircuitBreakerLayer.wrap(RetryLayer.wrap(stage, {"max_attempts": 2}), {})
    with_fallback = FallbackLayer.wrap(stacked)
    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")

    def timed(top: Any) -> float:
        async def many() -> None:
            token = announce(Call("llm", {}, "llm:m"))
            try:
                for _ in range(calls):
                    await top.ainvoke(io)
            finally:
                CALL.reset(token)

        loop = asyncio.new_event_loop()
        try:
            return (
                min(timeit.repeat(lambda: loop.run_until_complete(many()), number=1, repeat=5, timer=time.process_time))
                / calls
                * 1e6
            )
        finally:
            loop.close()

    without, with_ = timed(stacked), timed(with_fallback)
    return {
        "pipeline_call_fake": without,
        "pipeline_call_fallback_extra": max(with_ - without, 0.0),
        "python_unit_us": python_unit_us(),
    }


def _envelope(n: int = 0):  # noqa: ANN202
    from mas.runtime.contracts.receive_api import Envelope

    return Envelope(
        id=str(n),
        session="s1",
        sender="a",
        recipient="b",
        sent_at=1.0,
        body="hi",
        fields={"intent": "task"},
        headers={},
    )


def host_turn_cost(calls: int = 2_000) -> dict[str, float]:
    """Microseconds for one message through the inbox host: admitted, decided by its tables, one turn run by a stub that
    answers at once, delivered (``ReceiveHost.put``, sync). The tables of the host (life, admit, flow) are in it."""
    from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"}, send=lambda agent, body, cid, caller, ctx: "ok")
    counter = iter(range(10**9))
    return {"host_turn_put": _best(lambda: host.put(_envelope(next(counter))), calls)}


def stack_send_cost(calls: int = 5_000) -> dict[str, float]:
    """Microseconds for one send through a stack of two layers (a pass-through over a transport that answers): the
    traceparent stamped, the call entered at the top and handed down. The lifecycle table is not in a send."""
    import asyncio

    from mas.library.standard.lib.stack import Layer, Stack
    from mas.library.standard.lib.stack.envelope import Envelope

    class Bottom(Layer):
        needs_lower = False

        async def asend(self, envelope):  # noqa: ANN001, ANN202
            return "ok"

    class Top(Layer):
        needs_lower = True

    stack = Stack([Bottom(), Top()])
    stack.start()
    envelope = Envelope(payload="hi", meta={"target": "b", "sender": "a", "intent": "task"})

    async def many() -> None:
        for _ in range(calls):
            await stack.asend(envelope)

    loop = asyncio.new_event_loop()
    try:
        return {
            "stack_send": min(timeit.repeat(lambda: loop.run_until_complete(many()), number=1, repeat=5)) / calls * 1e6
        }
    finally:
        loop.close()
        stack.stop()


def session_op_cost(number: int = 50_000) -> dict[str, float]:
    """Microseconds for the tables of a session operation: the lifecycle step of ``pause``, the verdict on a change of
    the running spec and the route of a steer (``session/rules.py``), each one call."""
    from mas.runtime.session.rules import delta_verdict, status_step, steer_route

    return {
        "session_status_step": _best(lambda: status_step("running", "pause"), number),
        "session_delta_verdict": _best(lambda: delta_verdict(closed=False, invalid=False, stale=False), number),
        "session_steer_route": _best(
            lambda: steer_route("after", paused=False, peer=False, llm=True, turn=True), number
        ),
    }


def report() -> dict[str, dict[str, float]]:
    return {
        "step_us": step_cost(),
        "turn_us": turn_cost(),
        "kernel_us": kernel_turn_cost(),
        "driver_us": driver_turn_cost(),
        "host_us": host_turn_cost(),
        "stack_us": stack_send_cost(),
        "pipeline_us": pipeline_call_cost(),
        "session_us": session_op_cost(),
    }


if __name__ == "__main__":
    print(json.dumps({k: {n: round(v, 3) for n, v in d.items()} for k, d in report().items()}, indent=1))
