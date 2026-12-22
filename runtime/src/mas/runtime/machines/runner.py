#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The queue driver: tables and stores step on messages, executors answer commands, nothing else crosses.

A *machine* is a table (``machine/v1``): ``(state, input) -> (state, output, commands)``. A *store* is a pure Python
step ``(state, msg) -> (state, msgs)`` for data a table should not carry (rows, ids, holds). An *executor* is the
shared Python registered as an effect (``effects.py``): it gets the command's context and returns one answer out of
the closed set it declared. The only code that holds all three is this driver, and the only interface is the inbox.

One external message is run to quiescence::

    inbox -> machine.step(state, msg) -> (state', commands) -> executor -> answer -> inbox ...

A command whose effect is ``outer`` is not run here: it leaves through the outbox (a call for the engine, a reply for
the client) and its answer comes later as a new external message. ``Interpreter`` is the degenerate driver: one
machine, every effect inline, the answer fed back at once.

This module imports nothing of the testkit and nothing of the kernel.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mas.runtime.machines.effects import HOP_LIMIT, REGISTRY, Effect, EffectAnswerError, problems
from mas.runtime.machines.spec import Machine, State


@dataclass(frozen=True, slots=True)
class Msg:
    """One message on the inbox. ``to`` names a machine or a store; a table reads ``symbol`` (never the payload), a
    store reads ``payload``. ``ticket`` pairs an answer with the command that asked for it."""

    to: str
    symbol: str
    payload: Any = None
    ticket: int = 0


#: A store: pure ``(state, msg) -> (state, messages to put on the inbox)``.
Store = Callable[[Any, Msg], tuple[Any, list[Msg]]]


@dataclass
class Run:
    """What one external message caused: the output of every rule taken (``(machine, out)``), ``(effect, answer)`` for
    each effect that ran, and the commands left for the caller."""

    outs: list[tuple[str, str]]
    ran: list[tuple[str, str]]
    outbox: list[tuple[str, Any]]


class Runner:
    """Run machines and stores to completion on one inbox. The states are held by the caller, in a dict by name."""

    def __init__(
        self,
        machines: Mapping[str, Machine],
        registry: Mapping[str, Effect] | None = None,
        stores: Mapping[str, Store] | None = None,
    ) -> None:
        self.machines = dict(machines)
        self.stores = dict(stores or {})
        reg = REGISTRY if registry is None else registry
        bad = [f"{m.name}: {p}" for m in self.machines.values() for p in problems(m, dict(reg))]
        if bad:
            raise ValueError("; ".join(bad[:5]))
        self._effect = {(m.name, local): reg[name] for m in self.machines.values() for local, name, _a in m.effects}
        self._internal = {
            (m.name, i.from_effect, i.answer): i.name for m in self.machines.values() for i in m.inputs if i.from_effect
        }

    def run(
        self,
        states: dict[str, Any],
        first: Msg,
        ctx: Any = None,
        params: Mapping[str, tuple] | None = None,
    ) -> Run:
        """Take ``first`` and everything it causes. ``states`` is updated in place."""
        inbox: deque[Msg] = deque((first,))
        outs: list[tuple[str, str]] = []
        ran: list[tuple[str, str]] = []
        outbox: list[tuple[str, Any]] = []
        hops = 0
        while inbox:
            hops += 1
            if hops > HOP_LIMIT:
                raise EffectAnswerError(f"{first.to}: more than {HOP_LIMIT} steps; the effects feed each other")
            msg = inbox.popleft()
            machine = self.machines.get(msg.to)
            if machine is None:
                states[msg.to], more = self.stores[msg.to](states.get(msg.to), msg)
                inbox.extend(more)
                continue
            states[msg.to], out, _accepted, do = machine.fire(
                states[msg.to], msg.symbol, None if params is None else params.get(msg.to)
            )
            outs.append((msg.to, out))
            for local in do:
                eff = self._effect[(msg.to, local)]
                if eff.outer:
                    outbox.append((eff.name, ctx))
                    ran.append((eff.name, ""))
                    continue
                answer = eff.fn(ctx)
                ran.append((eff.name, "" if answer is None else answer))
                if answer is None:
                    if eff.answers:
                        raise EffectAnswerError(f"{eff.name} gave no answer; it declares {list(eff.answers)}")
                    continue
                if answer not in eff.answers:
                    raise EffectAnswerError(f"{eff.name} answered {answer!r}; it declares {list(eff.answers)}")
                inbox.append(Msg(msg.to, self._internal[(msg.to, local, answer)]))
        return Run(outs, ran, outbox)


class Interpreter:
    """Run one table to completion: take the rule of an input, run its effects, take the rule of each answer."""

    def __init__(self, machine: Machine, registry: Mapping[str, Effect] | None = None) -> None:
        self.machine = machine
        self._runner = Runner({machine.name: machine}, registry)

    def step(
        self, state: State, inp: str, ctx: Any = None, params: tuple | None = None
    ) -> tuple[State, list[str], list[tuple[str, str]]]:
        """One step. Returns ``(state, outputs, ran)``: the outputs of every rule taken, in order, and ``(effect,
        answer)`` for each effect that ran. ``ctx`` is what the effects get."""
        name = self.machine.name
        states = {name: state}
        res = self._runner.run(states, Msg(name, inp), ctx, None if params is None else {name: params})
        return states[name], [out for _m, out in res.outs], res.ran
