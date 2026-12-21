#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The command executor kit is mutation-tested: each broken executor turns its named invariant red; the executors of the
driver and the reference pass every invariant (so no invariant is vacuous: each has a mutant and a passing subject)."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.library.standard.plugins.hitl.responders import AutoApproveResponder
from mas.runtime.driver.executors import Context, Human, Memory, Model, Net, Reply, Tool
from mas.runtime.driver.executors.calls import Calls
from mas.runtime.driver.loop import Executor, serving
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.driver.world import DriverTrace, World
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.egress import (
    EmitClientResponse,
    EmitHitlRequest,
    InvokeEngineIo,
    RaiseBoundaryError,
    RequestCtxAssembly,
)
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.command_executor import (
    INVARIANTS,
    CommandExecutorConformance,
    CommandExecutorSubject,
    EchoTool,
    reference_scenario,
    run_invariants,
)


class _Raises(SimulatedEngine):
    async def ainvoke(self, io):
        raise RuntimeError("the engine failed")


def _calls(op: str, kind: str, engine: object | None = None):
    def scenario():
        kernel = RuntimeKernel()
        ios = (
            [InvokeEngineIo(correlation_id=n, op=op) for n in (1, 2)]
            if op == "TOOL_CALL"
            else [InvokeEngineIo(correlation_id=1, op=op)]
        )
        for io in ios:
            if op == "TOOL_CALL":
                kernel.q.apply("calls", "bind", cid=io.correlation_id, name=f"t{io.correlation_id}", args={"n": 1})
            kernel.q.apply("calls", "register", cid=io.correlation_id, kind=kind, op=op)
        return World(kernel=kernel, engine=engine or SimulatedEngine()), DriverTrace(), ios

    return scenario


def _failing(op: str, kind: str):
    return _calls(op, kind, _Raises())


def _human():
    requests = [EmitHitlRequest(request_id=n, question="ok?") for n in (1, 5)]
    return World(kernel=RuntimeKernel(), hitl=AutoApproveResponder()), DriverTrace(), requests


def _context():
    world = World(kernel=RuntimeKernel(), ctx=AutoCtxAssembler())
    return world, DriverTrace(), [RequestCtxAssembly(collect_id="c1"), RequestCtxAssembly(collect_id="c2")]


def _reply():
    return (
        World(kernel=RuntimeKernel()),
        DriverTrace(),
        [EmitClientResponse(content="done"), RaiseBoundaryError(code="GOV_BLOCK", message="no", policy_name="p")],
    )


def verdict(make, scenario, inv_id: str, failing=None) -> str:
    Drifting.n = 0
    (row,) = run_invariants(CommandExecutorSubject(make, "subject", scenario, failing), [inv_id])
    return row[2]


class Good(EchoTool):
    pass


class Strange(EchoTool):
    serves = ("InvokeEngineIo.NOPE",)


class Hasty(EchoTool):
    async def run(self, world, trace, commands):
        return ["done"]


class WrongId(EchoTool):
    async def run(self, world, trace, commands):
        return [EngineIoReturn(correlation_id=c.correlation_id + 1, response_kind="TOOL_RESULT") for c in commands]


class Mutates(EchoTool):
    async def run(self, world, trace, commands):
        for c in commands:
            c.__dict__["destructive"] = True
        return await super().run(world, trace, commands)


class Unwireable(EchoTool):
    async def run(self, world, trace, commands):
        return [EngineIoReturn(correlation_id=c.correlation_id, pricing={"x": float("nan")}) for c in commands]


class Raises(EchoTool):
    async def run(self, world, trace, commands):
        return [await world.engine.ainvoke(c) for c in commands]


class Drifting(EchoTool):
    """Answers by how many calls the class has seen: two fresh copies disagree."""

    n = 0

    async def run(self, world, trace, commands):
        Drifting.n += 1
        return [EngineIoReturn(correlation_id=c.correlation_id, text=str(Drifting.n)) for c in commands]


MUTANTS = [
    (Strange, "CX-01"),
    (Hasty, "CX-02"),
    (WrongId, "CX-03"),
    (Mutates, "CX-04"),
    (Drifting, "CX-05"),
    (Unwireable, "CX-06"),
    (Raises, "CX-07"),
]


def test_the_reference_is_correct() -> None:
    rows = run_invariants(CommandExecutorSubject(Good, "reference", reference_scenario))
    assert {r[0]: r[2] for r in rows} == {i: "ok" for i in INVARIANTS if i != "CX-07"}


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    if inv_id == "CX-07":
        got = verdict(cls, _failing("TOOL_CALL", "TOOL"), inv_id, failing=_failing("TOOL_CALL", "TOOL"))
    else:
        got = verdict(cls, reference_scenario, inv_id)
    assert got in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_an_executor_without_the_failing_scenario_is_not_held_to_it() -> None:
    assert [r[0] for r in run_invariants(CommandExecutorSubject(Good, "reference", reference_scenario))][-1] == "CX-06"


class TestModel(CommandExecutorConformance):
    make = staticmethod(Model)
    scenario = staticmethod(_calls("LLM_CALL", "LLM"))
    failing = staticmethod(_failing("LLM_CALL", "LLM"))


class TestTool(CommandExecutorConformance):
    make = staticmethod(Tool)
    scenario = staticmethod(_calls("TOOL_CALL", "TOOL"))
    failing = staticmethod(_failing("TOOL_CALL", "TOOL"))


class TestMemory(CommandExecutorConformance):
    make = staticmethod(Memory)
    scenario = staticmethod(_calls("MEMORY_OP", "MEMORY"))
    failing = staticmethod(_failing("MEMORY_OP", "MEMORY"))


class TestNet(CommandExecutorConformance):
    make = staticmethod(Net)
    scenario = staticmethod(_calls("TRANSPORT_MSG", "TRANSPORT"))
    failing = staticmethod(_failing("TRANSPORT_MSG", "TRANSPORT"))


class TestHuman(CommandExecutorConformance):
    make = staticmethod(Human)
    scenario = staticmethod(_human)


class TestContext(CommandExecutorConformance):
    make = staticmethod(Context)
    scenario = staticmethod(_context)


class TestReply(CommandExecutorConformance):
    make = staticmethod(Reply)
    scenario = staticmethod(_reply)


def test_the_loop_refuses_a_table_with_a_missing_a_doubled_or_an_unknown_kind() -> None:
    every = [Model(), Tool(), Memory(), Net(), Human(), Context(), Reply()]
    assert set(serving(every))
    with pytest.raises(LookupError, match="no executor serves"):
        serving(every[1:])
    with pytest.raises(ValueError, match="served by"):
        serving([*every, EchoTool()])
    with pytest.raises(ValueError, match="never gives"):
        serving([Strange()])
    assert issubclass(Calls, Executor)
