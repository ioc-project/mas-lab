#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The process cassette: what crossed the edge of the driver, written down so a feed replays with no executor.

A uuid or a clock reading a run mints is written ``<uuid>`` or ``<time>`` (as in the kernel cassette), so a replay in
another run compares equal. ``recording(table)`` wraps every executor of a table: each call it serves becomes one line
of a :class:`Tape`, the commands it took and the answers (or the error) it gave, as values of the wire
(``machines/wire.py``: commands and answers of the kernel are their canonical JSON, a table's ``Do`` and ``Said`` are
tagged). ``replaying(table, tape)`` gives executors that return the recorded answers and refuse a command that is not
the recorded one, so the same machine, fed the same message, must give the same stream: that is the oracle for a
machine that is rewritten (the kernel cassette, ``cassette.py``, is the one for the inside of the kernel). The bytes
of a tape are canonical, so they are the same on any hash seed; ``digest`` is their hash.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from mas.runtime.driver.loop import Executor, Fault
from mas.runtime.driver.tables import Do, Said
from mas.runtime.machines import wire
from mas.testkit.machines.cassette import plain
from pydantic import BaseModel


class CassetteMismatch(AssertionError):
    """A replayed feed asked an executor for something the tape does not hold at that place."""


def wire_form(symbol: Any) -> Any:
    """A command, an answer or a message as plain data: the symbols of the kernel by their canonical JSON, a table's
    ``Do``, ``Said`` and ``Fault`` tagged, an input by name."""
    if isinstance(symbol, BaseModel):
        return plain(json.loads(wire.encode(symbol)))  # an id minted for this run reads ``<uuid>``
    if isinstance(symbol, Do):
        return {"Do": symbol.op}
    if isinstance(symbol, Said):
        return {"Said": symbol.input}
    if isinstance(symbol, Fault):
        return {"Fault": symbol.kind, "error": type(symbol.error).__name__}
    if isinstance(symbol, str):
        return {"input": symbol}
    raise TypeError(f"{type(symbol).__name__} is not a value of the wire")


def _from_wire(form: Any, role: str) -> Any:
    if "Said" in form:
        return Said(form["Said"])
    return wire.decode(wire.dumps(form), role)


class Tape:
    """The lines of one feed, in order: ``{"executor", "commands", "answers"}`` (or ``"raised"``: the error's class)."""

    def __init__(self, lines: list[dict[str, Any]] | None = None) -> None:
        self.lines: list[dict[str, Any]] = lines if lines is not None else []

    def dumps(self) -> bytes:
        return b"\n".join(wire.dumps(line) for line in self.lines) + b"\n"

    def digest(self) -> str:
        return wire.digest(self.lines)

    @classmethod
    def loads(cls, data: bytes | str) -> Tape:
        return cls([json.loads(line) for line in data.splitlines() if line.strip()])


class _Tapped(Executor):
    """The executor it wraps, with every call written to the tape."""

    def __init__(self, inner: Executor, tape: Tape) -> None:
        self.inner, self.tape = inner, tape
        self.name, self.serves, self.answers, self.deferred = inner.name, inner.serves, inner.answers, inner.deferred

    def _write(self, commands: list[Any], answers: list[Any] | None, error: BaseException | None) -> None:
        line: dict[str, Any] = {"executor": self.name, "commands": [wire_form(c) for c in commands]}
        if error is not None:
            line["raised"] = type(error).__name__
        else:
            line["answers"] = [wire_form(a) for a in answers or ()]
        self.tape.lines.append(line)

    async def run(self, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
        try:
            answers = await self.inner.run(world, trace, commands)
        except BaseException as exc:
            self._write(commands, None, exc)
            raise
        self._write(commands, answers, None)
        return answers

    def run_sync(self, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
        try:
            answers = self.inner.run_sync(world, trace, commands)
        except BaseException as exc:
            self._write(commands, None, exc)
            raise
        self._write(commands, answers, None)
        return answers


def recording(table: dict[str, Executor]) -> tuple[dict[str, Executor], Tape]:
    """``table`` with each executor wrapped (once, however many kinds it serves), and the tape they write."""
    tape, wrapped = Tape(), {}
    return {kind: wrapped.setdefault(id(ex), _Tapped(ex, tape)) for kind, ex in table.items()}, tape


class _Replayed(Executor):
    def __init__(self, inner: Executor, tape: Tape, cursor: list[int]) -> None:
        self.tape, self.cursor = tape, cursor
        self.name, self.serves, self.answers, self.deferred = inner.name, inner.serves, inner.answers, inner.deferred

    def _next(self, commands: Sequence[Any]) -> list[Any]:
        at = self.cursor[0]
        if at >= len(self.tape.lines):
            raise CassetteMismatch(f"{self.name} was asked for {[wire_form(c) for c in commands]} after the tape ended")
        line = self.tape.lines[at]
        asked = [wire_form(c) for c in commands]
        if line["executor"] != self.name or line["commands"] != asked:
            raise CassetteMismatch(f"line {at}: the tape has {line['executor']} {line['commands']}, the feed {asked}")
        self.cursor[0] += 1
        if "raised" in line:
            raise RuntimeError(line["raised"])
        return [_from_wire(a, "answer") for a in line["answers"]]

    async def run(self, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
        return self._next(commands)

    def run_sync(self, world: Any, trace: Any, commands: list[Any]) -> list[Any]:
        return self._next(commands)


def replaying(table: dict[str, Executor], tape: Tape) -> dict[str, Executor]:
    """``table`` with each executor replaced by one that gives what the tape holds, in order (it must be asked the
    same). A feed over it runs with nothing of the world."""
    cursor, replaced = [0], {}
    return {kind: replaced.setdefault(id(ex), _Replayed(ex, tape, cursor)) for kind, ex in table.items()}


def left_over(table: dict[str, Executor]) -> int:
    """Lines of the tape a replay did not read (it must read them all)."""
    ex = next(iter(table.values()))
    return len(ex.tape.lines) - ex.cursor[0]  # type: ignore[attr-defined]
