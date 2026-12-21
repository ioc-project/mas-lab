#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A table (``machine/v1``) driven by the generic loop: the same ``drive`` and the same executors as the kernel.

A table says ``(state, input) -> (state, output, commands)``; the commands are the effects (``do:``) of the rule taken.
Here each is a :class:`Do` (its ``op`` is the effect, ``stack.start_layers``), so its kind for the loop is
``Do.stack.start_layers``; an executor serves it and gives back :class:`Said`, an input of the table, or nothing. The
state is a value the caller holds: :meth:`Driven.fire` takes it and returns the next one with the output of the first
rule, as ``Machine.run`` does, so a call site changes one line. :meth:`Driven.afire` is the async twin; the sync one
goes through ``drive_sync``. A table that asks for nothing is stepped directly (the loop would add nothing).

An executor that raises does not unwind the loop: the loop gives the machine a ``Fault``, which keeps the error (and
takes the input ``on_raise`` names for it in its file, if any); the loop finishes and the first error is raised
when it is over, after the caller's state has followed the table (``keep``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mas.runtime.driver.loop import Executor, Fault, Tap, drive, drive_sync
from mas.runtime.driver.world import DriverTrace
from mas.runtime.machines.effects import HOP_LIMIT
from mas.runtime.machines.spec import Machine, State


@dataclass(frozen=True, slots=True)
class Do:
    """A command of a table: the effect it asks for, by name (``group.verb``)."""

    op: str


@dataclass(frozen=True, slots=True)
class Said:
    """An answer: the input of the table it feeds back."""

    input: str


class Feed:
    """The world of one run of a table: what the caller binds for its executors, and what the run leaves."""

    __slots__ = ("ctx", "max_auto_steps", "outs", "accepted", "errors", "returned")

    def __init__(
        self, ctx: Any = None, steps: int | None = HOP_LIMIT, returned: Mapping[str, str] | None = None
    ) -> None:
        self.ctx = ctx
        #: Command -> the input its table takes when the executor returned (``on_return`` in the file).
        self.returned: Mapping[str, str] = returned or {}
        self.max_auto_steps: int | None = steps
        self.outs: list[str] = []
        self.accepted = True
        self.errors: list[BaseException] = []


class Stepping:
    """The machine of the loop for one table: it holds the state and takes an input by name (a ``str`` or a ``Said``).
    ``again`` reads the owner's state afresh before each answer is taken (a command may have changed it)."""

    takes_faults = True  # an executor that raises is a ``Fault`` message: the error is kept and raised at the end
    __slots__ = ("machine", "state", "params", "again", "_inputs", "_names", "_words", "_raised")

    def __init__(self, driven: Driven, state: State, params: tuple | None, again: Callable[[], State] | None) -> None:
        self.machine, self.state, self.params, self.again = driven.machine, state, params, again
        self._inputs, self._names, self._words, self._raised = driven.inputs, driven.names, driven.words, driven.raised

    def admit(self, world: Feed, msg: Any) -> bool:
        return isinstance(msg, Fault) or (msg if isinstance(msg, str) else msg.input) in self._inputs

    def step(self, world: Feed, trace: DriverTrace, msg: Any) -> Sequence[Do]:
        if world.outs and self.again is not None:
            self.state = self.again()
        if isinstance(msg, Fault):
            world.errors.append(msg.error)
            if (inp := self._raised.get(msg.kind.removeprefix("Do."))) is None:
                return []
        else:
            inp = msg if isinstance(msg, str) else msg.input
        self.state, out, accepted, do = self.machine.fire(self.state, inp, self.params)
        if not world.outs:
            world.accepted = accepted
        world.outs.append(out)
        commands = [Do(self._names[local]) for local in do]
        if (word := self._words.get(out)) is not None:
            commands.append(Do(word))
        return commands

    def abandon(self, world: Feed, trace: DriverTrace, left: int) -> None:
        raise RuntimeError(f"{self.machine.name}: the effects feed each other (more than {HOP_LIMIT} steps)")

    def finish(self, world: Feed, trace: DriverTrace) -> None:
        return None


class Driven:
    """A table and the executors of its commands. ``table`` is ``serving(...)`` of the executors for every ``Do`` kind
    the library's tables give; this machine's own kinds must all be served in it."""

    def __init__(
        self,
        machine: Machine,
        table: dict[str, Executor],
        taps: Sequence[Tap] = (),
        words: Mapping[str, str] | None = None,
    ) -> None:
        self.machine, self.table, self.taps = machine, table, tuple(taps)
        #: Output word -> the command it stands for: a table that says ``wait`` or ``sleep`` and takes ``tick`` next has
        #: no effect of its own to ask for, its word is the command.
        self.words = dict(words or {})
        self.asks = bool(machine.effects or self.words)
        self.inputs = frozenset(i.name for i in machine.inputs)
        self.names = {local: name for local, name, _answers in machine.effects}
        #: Command -> the input the table takes when the executor returned / raised (``on_return``, ``on_raise``).
        self.returned, self.raised = dict(machine.on_return), dict(machine.on_raise)
        asked = [*self.names.values(), *self.words.values()]
        if missing := sorted(f"Do.{name}" for name in asked if f"Do.{name}" not in table):
            raise LookupError(f"{machine.name}: no executor serves {', '.join(missing)}")

    @staticmethod
    def _end(
        step: Stepping, feed: Feed, trace: DriverTrace, keep: Callable[[State], None] | None
    ) -> tuple[State, list[str], bool]:
        if trace.rejected_ingress:
            raise KeyError(f"{step.machine.name}: no input {trace.rejected_ingress[0]!r}")
        if feed.errors:
            if keep is not None:
                keep(step.state)  # the table moved even though a command failed: the caller's state follows it
            raise feed.errors[0]
        return step.state, feed.outs, feed.accepted

    def run(
        self,
        state: State,
        event: str,
        ctx: Any = None,
        params: tuple | None = None,
        *,
        keep: Callable[[State], None] | None = None,
        again: Callable[[], State] | None = None,
        steps: int | None = HOP_LIMIT,
    ) -> tuple[State, list[str], bool]:
        """``Machine.run(state, event, params)``, and every command the rules ask for run by its executor: the next
        state, the output of every step taken (the first is the event's own) and whether the event was accepted.
        When a command failed, ``keep`` is given the state the table reached and then the first error is raised. A
        table whose commands feed each other is held to ``steps`` (a loop that ends when the world runs out of work,
        a host serving its queue, says ``None``)."""
        if not self.asks:
            nxt, out, accepted = self.machine.run(state, event, params)
            return nxt, [out], accepted
        step, feed = Stepping(self, state, params, again), Feed(ctx, steps, self.returned)
        return self._end(step, feed, drive_sync(feed, step, self.taps, self.table, event), keep)  # type: ignore[arg-type]

    async def arun(
        self,
        state: State,
        event: str,
        ctx: Any = None,
        params: tuple | None = None,
        *,
        keep: Callable[[State], None] | None = None,
        again: Callable[[], State] | None = None,
        steps: int | None = HOP_LIMIT,
    ) -> tuple[State, list[str], bool]:
        """:meth:`run` for async callers: the executors are awaited."""
        if not self.asks:
            nxt, out, accepted = self.machine.run(state, event, params)
            return nxt, [out], accepted
        step, feed = Stepping(self, state, params, again), Feed(ctx, steps, self.returned)
        return self._end(step, feed, await drive(feed, step, self.taps, self.table, event), keep)  # type: ignore[arg-type]

    def fire(
        self, state: State, event: str, ctx: Any = None, params: tuple | None = None, **how: Any
    ) -> tuple[State, str, bool]:
        """:meth:`run` with the output of the event's own step only: what ``Machine.run`` gives."""
        nxt, outs, accepted = self.run(state, event, ctx, params, **how)
        return nxt, outs[0], accepted

    async def afire(
        self, state: State, event: str, ctx: Any = None, params: tuple | None = None, **how: Any
    ) -> tuple[State, str, bool]:
        nxt, outs, accepted = await self.arun(state, event, ctx, params, **how)
        return nxt, outs[0], accepted
