#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The generic driver: a machine steps on messages, executors answer its commands, nothing else crosses.

The loop knows no kernel, model, tool or human. It holds a **machine** (``step(world, trace, message) -> commands``,
the only code that decides: the kernel, carried by its tables), **taps** (observers called before and after each step;
one may report a fault as one more command), **executors** (one per kind of command, each declaring the answers it may
give; its answers go back on the queue) and the **world** the caller keeps. A message is run to quiescence, or until
the step budget is spent and the machine gives the turn up. An answer outside the declared set raises
:class:`UndeclaredAnswer`. Commands and answers are values of the wire (``machines/wire.py``): a recorded feed
replays with no executor. Nothing here reads a clock, a file or the environment; the only thing awaited is an
executor.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mas.runtime.driver.world import DriverStep, DriverTrace, World
from mas.runtime.edge.bus import UndeclaredAnswer
from mas.runtime.machines.wire import NOTHING, command_kinds, kind_of
from mas.runtime.schema.egress import EgressSymbol


class Executor:
    """Takes commands of the kinds it serves, gives answers (ingress symbols) of the types it declares. ``deferred``:
    it takes all its commands of a step together, after the others ran (calls that run side by side). It never changes a
    command, and writes only what it owns of the world."""

    name = ""
    serves: tuple[str, ...] = ()
    answers: tuple[type, ...] = ()
    deferred = False

    async def run(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        raise NotImplementedError

    def run_sync(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        """The same, for :func:`drive_sync`. An executor that can run without an event loop overrides it (and its
        ``run`` calls it); the others cannot be driven from a thread that does not await."""
        raise NeedsLoop(f"{self.name} runs in an event loop: drive it with the async loop")


class Tap:
    """Looks at a message before the machine takes it and at the commands it gave; a command returned is a fault: it is
    served and the feed ends."""

    name = ""

    def before(self, world: World, trace: DriverTrace, msg: Any) -> EgressSymbol | None:
        return None

    def after(self, world: World, trace: DriverTrace, msg: Any, commands: Sequence[Any]) -> EgressSymbol | None:
        return None


class Machine(Protocol):
    def admit(self, world: World, msg: Any) -> bool: ...

    def step(self, world: World, trace: DriverTrace, msg: Any) -> Sequence[Any]: ...

    def abandon(self, world: World, trace: DriverTrace, left: int) -> None: ...

    def finish(self, world: World, trace: DriverTrace) -> None: ...


@dataclass(frozen=True, slots=True)
class Fault:
    """What an executor that raised becomes, for a machine that takes faults (``takes_faults``): the kind of the command
    it was serving and the error. It is a message of the loop, not a value of the wire: the machine says what follows
    (a table takes an input for it, or keeps the error), and the error is the caller's to raise when the feed is over.
    A machine that does not take faults (the kernel) sees the error raised, as before."""

    kind: str
    error: BaseException


class NeedsLoop(RuntimeError):
    """A sync loop met a command whose executor waits on an event loop."""


class UnservedCommand(LookupError):
    """The machine can give a command no executor serves."""


def serving(executors: Sequence[Executor], kinds: Iterable[str] | None = None) -> dict[str, Executor]:
    """Kind of command -> its executor: one each, only kinds the machine gives (the kernel's by default), every kind
    served (but the one that asks nothing)."""
    known, table = set(command_kinds() if kinds is None else kinds), {}
    for ex in executors:
        for kind in ex.serves:
            if kind not in known:
                raise ValueError(f"{ex.name} serves {kind}, which the kernel never gives")
            if kind in table:
                raise ValueError(f"{kind} is served by {table[kind].name} and by {ex.name}")
            table[kind] = ex
    if missing := sorted(known - set(table) - {NOTHING}):
        raise UnservedCommand(f"no executor serves {', '.join(missing)}")
    return table


def _checked(ex: Executor, answers: list[Any]) -> list[Any]:
    for answer in answers:
        if not isinstance(answer, ex.answers):
            raise UndeclaredAnswer(f"{ex.name} answered {type(answer).__name__}, which it does not declare")
    return answers


def _plan(table: dict[str, Executor], commands: Sequence[Any]) -> list[tuple[Executor, list[Any]]]:
    """Each command to its executor in order; what an executor takes together comes after the others."""
    plan: list[tuple[Executor, list[Any]]] = []
    batches: dict[Executor, list[Any]] = {}
    for command in commands:
        ex = table.get(kind_of(command))
        if ex is None:
            continue
        if ex.deferred:
            batches.setdefault(ex, []).append(command)
        else:
            plan.append((ex, [command]))
    return plan + list(batches.items())


async def _serve(
    world: World, trace: DriverTrace, table: dict[str, Executor], commands: Sequence[Any], faults: bool
) -> list[Any]:
    answers: list[Any] = []
    for ex, batch in _plan(table, commands):
        try:
            got = await ex.run(world, trace, batch)
        except (Exception, asyncio.CancelledError) as exc:
            if not faults or isinstance(exc, NeedsLoop):
                raise
            answers.append(Fault(kind_of(batch[0]), exc))
        else:
            answers += _checked(ex, got)
    return answers


def _serve_sync(
    world: World, trace: DriverTrace, table: dict[str, Executor], commands: Sequence[Any], faults: bool
) -> list[Any]:
    answers: list[Any] = []
    for ex, batch in _plan(table, commands):
        try:
            got = ex.run_sync(world, trace, batch)
        except Exception as exc:
            if not faults or isinstance(exc, NeedsLoop):
                raise
            answers.append(Fault(kind_of(batch[0]), exc))
        else:
            answers += _checked(ex, got)
    return answers


def _feed(world: World, trace: DriverTrace, machine: Machine, taps: Sequence[Tap], first: Any):
    """The loop itself, with no waiting in it: it yields the commands of each step and takes the answers back (a
    generator: :func:`drive` serves them awaiting, :func:`drive_sync` serves them in the calling thread)."""
    queue: deque[Any] = deque([first])
    steps = 0
    limit = world.max_auto_steps
    while queue and (limit is None or steps < limit):
        msg = queue.popleft()
        if not machine.admit(world, msg):
            trace.rejected_ingress.append(msg)
            continue
        fault = None
        for tap in taps:
            if (fault := tap.before(world, trace, msg)) is not None:
                break
        commands: Sequence[Any] = ()
        if fault is None:
            commands = machine.step(world, trace, msg)
            trace.steps.append(DriverStep(ingress=msg, egress=list(commands)))
            for tap in taps:
                if (fault := tap.after(world, trace, msg, commands)) is not None:
                    break
        if fault is not None:
            yield [fault]
            break
        steps += 1
        queue.extend((yield commands))
    if queue:
        machine.abandon(world, trace, len(queue))
    machine.finish(world, trace)


async def drive(
    world: World,
    machine: Machine,
    taps: Sequence[Tap],
    table: dict[str, Executor],
    first: Any,
) -> DriverTrace:
    """Run ``first`` and every answer it causes to quiescence, or until the step budget is spent."""
    trace = DriverTrace()
    faults = bool(getattr(machine, "takes_faults", False))
    feed = _feed(world, trace, machine, taps, first)
    try:
        commands = next(feed)
        while True:
            commands = feed.send(await _serve(world, trace, table, commands, faults))
    except StopIteration:
        return trace


def drive_sync(
    world: World,
    machine: Machine,
    taps: Sequence[Tap],
    table: dict[str, Executor],
    first: Any,
) -> DriverTrace:
    """:func:`drive` for a caller that cannot await: the same loop, the same table and the same executors, each asked
    through ``run_sync`` (an executor that has to wait for an event loop refuses with :class:`NeedsLoop`)."""
    trace = DriverTrace()
    faults = bool(getattr(machine, "takes_faults", False))
    feed = _feed(world, trace, machine, taps, first)
    try:
        commands = next(feed)
        while True:
            commands = feed.send(_serve_sync(world, trace, table, commands, faults))
    except StopIteration:
        return trace
