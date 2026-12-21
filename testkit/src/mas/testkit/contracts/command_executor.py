#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The command executor conformance kit: what the loop of the driver asks of the code that serves a command.

The kernel is a machine and does no effect. It gives commands (an engine call, a question to a person, a request for
context, a reply) and takes answers; an *executor* is the code in between (``runtime/driver/executors``). The loop
sends each command to the executor of its kind and puts its answers back on the queue as messages. It can do that only
if an executor keeps a contract, and a Rust kernel or a replay can only stand in for the executors if the contract is
closed. An executor is conformant when, over a grid of commands:

- ``serves_known_kinds``: it declares the kinds of command it serves, each a kind the kernel can give, and answers types
  that are answers (ingress symbols); it serves each kind of its grid;
- ``answers_in_the_declared_set``: every answer is of a type it declares, whatever the command (an executor that
declares none gives none);
- ``answers_name_their_command``: an answer carries the id of the command it answers (the correlation id of a call, the
  request id of a question, the collect id of a request for context), so the machine can pair them;
- ``leaves_the_command_alone``: the command is the same value, byte for byte on the wire, after the call;
- ``is_deterministic``: two fresh executors given the same world and commands give the same answers;
- ``answers_cross_the_wire``: every answer is written as canonical JSON and read back as itself, so a recorded run can
  stand in for the executor;
- ``failure_is_an_answer``: an executor that declares it (``failing``) answers an ERROR return when the engine it calls
  raises, and does not raise itself (a call that never answered would leave the kernel waiting).

An executor is given the world; it reads it and writes only what it owns, which the kit does not see (the machine's
state is not part of any command).

Run it in pytest::

    class TestMyExecutor(CommandExecutorConformance):
        make = staticmethod(MyExecutor)
        scenario = staticmethod(my_scenario)

The subject's ``scenario()`` builds a fresh ``(world, trace, commands)``; its ``failing()`` (optional) builds the same
with an engine that raises.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mas.runtime.machines import wire
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()
ID_FIELDS = ("correlation_id", "request_id", "collect_id")

Scenario = Callable[[], tuple[Any, Any, list[Any]]]


@dataclass
class CommandExecutorSubject:
    make: Callable[[], Any]
    name: str
    scenario: Scenario
    failing: Scenario | None = None


def declared(subject: CommandExecutorSubject) -> set[str]:
    """The optional features the subject declares: a scenario in which the engine it calls raises."""
    return {"failing"} if subject.failing is not None else set()


def serve(executor: Any, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
    """What ``executor`` answers to ``commands``, as the loop gives them: together when it takes a batch, else one by
    one."""
    batches = [commands] if executor.deferred else [[c] for c in commands]
    return [a for batch in batches for a in asyncio.run(executor.run(world, trace, batch))]


def _answers(subject: CommandExecutorSubject) -> tuple[Any, list[Any], list[Any]]:
    world, trace, commands = subject.scenario()
    return subject.make(), commands, serve(subject.make(), world, trace, commands)


@invariant(
    "CX-01",
    "It declares the kinds it serves (kinds the kernel gives), answers of ingress types, and serves each kind given.",
)
def _declares(s: CommandExecutorSubject) -> None:
    ex = s.make()
    assert ex.name and ex.serves, f"{s.name}: no name or no kind served"
    unknown = [k for k in ex.serves if k not in wire.command_kinds()]
    assert not unknown, f"{s.name}: serves {unknown}, which the kernel never gives"
    assert all(a in wire.ANSWERS.values() for a in ex.answers), f"{s.name}: declares {ex.answers}, not ingress symbols"
    _world, _trace, commands = s.scenario()
    assert commands, f"{s.name}: the scenario holds no command"
    foreign = [wire.kind_of(c) for c in commands if wire.kind_of(c) not in ex.serves]
    assert not foreign, f"{s.name}: is given {foreign}, which it does not serve"
    assert {wire.kind_of(c) for c in commands} == set(ex.serves), f"{s.name}: the scenario misses a kind it serves"


@invariant("CX-02", "Every answer is of a type the executor declares; an executor that declares none gives none.")
def _in_set(s: CommandExecutorSubject) -> None:
    ex, _commands, answers = _answers(s)
    for answer in answers:
        assert isinstance(answer, ex.answers), f"{s.name}: answered {type(answer).__name__}, declares {ex.answers}"


@invariant("CX-03", "An answer carries the id of the command it answers (correlation, request or collect id).")
def _names_its_command(s: CommandExecutorSubject) -> None:
    ex, commands, answers = _answers(s)
    for answer in answers:
        for field in ID_FIELDS:
            if hasattr(answer, field) and any(hasattr(c, field) for c in commands):
                ids = {getattr(c, field) for c in commands if hasattr(c, field)}
                assert getattr(answer, field) in ids, (
                    f"{s.name}: {type(answer).__name__}.{field} names no command: {ids}"
                )


@invariant("CX-04", "The command is the same value after the call as before (the same bytes on the wire).")
def _leaves_alone(s: CommandExecutorSubject) -> None:
    world, trace, commands = s.scenario()
    before = [wire.encode(c) for c in commands]
    serve(s.make(), world, trace, commands)
    assert [wire.encode(c) for c in commands] == before, f"{s.name}: changed a command it was given"


@invariant("CX-05", "Two fresh executors given the same world and commands give the same answers.")
def _deterministic(s: CommandExecutorSubject) -> None:
    runs = []
    for _ in range(2):
        world, trace, commands = s.scenario()
        runs.append([wire.encode(a) for a in serve(s.make(), world, trace, commands)])
    assert runs[0] == runs[1], f"{s.name}: two fresh executors answered the same commands differently"


@invariant("CX-06", "Every answer is canonical JSON on the wire and reads back as itself.")
def _crosses_the_wire(s: CommandExecutorSubject) -> None:
    _ex, _commands, answers = _answers(s)
    for answer in answers:
        try:
            back = wire.decode(wire.encode(answer), "answer")
        except (ValueError, TypeError) as exc:
            raise AssertionError(f"{s.name}: {type(answer).__name__} is not a value of the wire: {exc}") from exc
        assert back == answer, f"{s.name}: {type(answer).__name__} did not read back as itself"


@invariant(
    "CX-07",
    "When the engine it calls raises, the executor answers an ERROR return that names the call; it does not raise.",
)
def _failure_is_an_answer(s: CommandExecutorSubject) -> None:
    assert s.failing is not None
    world, trace, commands = s.failing()
    try:
        answers = serve(s.make(), world, trace, commands)
    except Exception as exc:  # noqa: BLE001 (the finding is that it raised)
        raise AssertionError(f"{s.name}: raised {type(exc).__name__} instead of answering an ERROR return") from exc
    calls = [c for c in commands if isinstance(c, InvokeEngineIo)]
    errors = {a.correlation_id for a in answers if isinstance(a, EngineIoReturn) and a.response_kind == "ERROR"}
    assert errors == {c.correlation_id for c in calls}, f"{s.name}: ERROR returns {errors} for calls {calls}"


class EchoTool:
    """The reference executor: serves one kind, answers the return of the call it was given, writes nothing."""

    name = "E-REFERENCE"
    serves = ("InvokeEngineIo.TOOL_CALL",)
    answers = (EngineIoReturn,)
    deferred = False

    async def run(self, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
        answers = []
        for c in commands:
            try:
                engine = getattr(world, "engine", None)
                if engine is not None:
                    engine(c)  # the engine the world gives it, when it gives one
            except Exception as exc:  # noqa: BLE001 - a failure of the engine is an answer, never a raise
                answers.append(
                    EngineIoReturn(
                        correlation_id=c.correlation_id, response_kind="ERROR", text=f"call {c.correlation_id}: {exc}"
                    )
                )
            else:
                answers.append(
                    EngineIoReturn(
                        correlation_id=c.correlation_id, response_kind="TOOL_RESULT", text=f"echo {c.correlation_id}"
                    )
                )
        return answers

    @staticmethod
    def failing() -> tuple[Any, Any, list[Any]]:
        """The reference scenario over an engine that raises."""

        class Down:
            @staticmethod
            def engine(_command: Any) -> None:
                raise RuntimeError("the engine is down")

        return Down(), object(), [InvokeEngineIo(correlation_id=n, op="TOOL_CALL") for n in (1, 2, 7)]


def reference_scenario() -> tuple[Any, Any, list[Any]]:
    return object(), object(), [InvokeEngineIo(correlation_id=n, op="TOOL_CALL") for n in (1, 2, 7)]


KIT = Kit(INVARIANTS, "command_executor", declared)
run_invariants = KIT.run


def load_target(target: str) -> tuple[type, str]:
    """``reference`` is the reference executor of the kit; ``module:Class`` is any executor."""
    if target == "reference":
        return EchoTool, "reference"
    from mas.testkit.validate import load_class_of

    return load_class_of(target, "command_executor")


def subject_for(cls: type, plugin_name: str, params: dict) -> CommandExecutorSubject:
    """The subject of an executor named on the command line: its own ``scenario`` and ``failing`` (static methods of
    the class) when it has them, else the reference grid."""
    return CommandExecutorSubject(
        lambda: cls(**params),
        plugin_name,
        getattr(cls, "scenario", reference_scenario),
        getattr(cls, "failing", None),
    )


class CommandExecutorConformance(Conformance):
    """Pytest mixin: subclass it, set ``make`` and ``scenario`` (and ``failing``), and every invariant runs as a
    test."""

    kit = KIT

    make: Callable[[], Any]
    scenario: Scenario
    failing: Scenario | None = None

    def _subject(self) -> CommandExecutorSubject:
        return CommandExecutorSubject(self.make, type(self).__name__, self.scenario, self.failing)
