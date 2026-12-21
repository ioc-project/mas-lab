#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Effects: the shared Python a rule of a table may ask for by name (the queue driver that runs them is ``runner.py``).

A table says *what happens next*; an effect is *how a thing is done* (ask governance, write a ledger row, hold for a
human). A rule names effects (``do: [gov]``); the host runs them after the rule, and the answer each returns, one symbol
out of the closed set it declared, is fed back to the same table as an internal input (``from: gov, answer: allow``)
in the same step, until nothing is left (run to completion). The table never calls Python and an effect never decides
a phase: the phase is a variable of the table, set by the rule that took the answer.

An effect is registered once under ``<group>.<verb>`` with a contract id and the closed set of its answers; one that
answers outside the set is a bug and raises :class:`EffectAnswerError`. ``reads`` and ``writes`` name the fields of
the host state it touches; the kit checks it touches no others and that a failing effect leaves the state as it was.

This module imports nothing of the testkit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from mas.runtime.machines.spec import Machine

HOP_LIMIT = 1000  # effects that keep asking for each other forever are an error, not a hang


class EffectAnswerError(RuntimeError):
    """An effect answered with a symbol it did not declare, or a table has no input for the answer."""


@dataclass(frozen=True)
class Effect:
    name: str
    contract: str
    answers: tuple[str, ...]
    fn: Callable[..., str | None]
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    #: ``True``: the command is not run by an executor of this process but handed to the caller (the engine, the
    #: client); its answer comes back later as an input of its own.
    outer: bool = False


REGISTRY: dict[str, Effect] = {}


def effect(
    name: str,
    *,
    contract: str,
    answers: tuple[str, ...] = (),
    reads: tuple[str, ...] = (),
    writes: tuple[str, ...] = (),
    outer: bool = False,
) -> Callable[[Callable[..., str | None]], Callable[..., str | None]]:
    """Register ``fn(ctx)`` as the effect ``name``; it returns one of ``answers`` (or ``None`` when it has none)."""

    def register(fn: Callable[..., str | None]) -> Callable[..., str | None]:
        if name in REGISTRY:
            raise ValueError(f"the effect {name} is registered twice")
        REGISTRY[name] = Effect(name, contract, tuple(answers), fn, tuple(reads), tuple(writes), outer)
        return fn

    return register


def problems(machine: Machine, registry: dict[str, Effect] | None = None) -> list[str]:
    """What is wrong with the effects a table calls against the registry: an effect nobody registered, an answer the
    table lists that the effect does not give, an answer the effect gives that the table has no input for."""
    reg = REGISTRY if registry is None else registry
    out: list[str] = []
    taken = {(i.from_effect, i.answer) for i in machine.inputs if i.from_effect}
    for local, name, answers in machine.effects:
        known = reg.get(name)
        if known is None:
            out.append(f"{local}: the effect {name} is not registered")
            continue
        out += [f"{local}: {name} never answers {a!r}" for a in answers if a not in known.answers]
        out += [
            f"{local}: {name} may answer {a!r}, which the table has no input for"
            for a in known.answers
            if (local, a) not in taken
        ]
    return out
