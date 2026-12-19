#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Policies and workflows as machines: tables that join a veto and answer before the thing happens.

A veto is a transition the scheduler offers before it acts (``dp_scheduler.call``: a model or tool call is about to
leave; ``dp_scheduler.result``: a result is about to reach the model; ``dp_scheduler.resolved``: a human answered).
The kernel builds the *facts* of the event (``op``, ``tool``, ``args``, ``ok``, ``answer``; no text) and offers them
to a :class:`PolicySet`. Each table in the set that has an input for the event, whose ``when`` holds for the facts,
takes that input; what it says is its answer. A host may add the fact ``params`` (name -> number): the values the
table's ``params`` read in that step. The strictest answer wins (``allow`` < ``hold`` < ``block`` < ``end``),
so adding a table can only make the agent safer: it never opens a door another table closed.

A table is finite-state; it sees only the *symbol* of the input (``refund_big``), never the amount. The ``when`` of an
input is the one place a value is read, by a small safe expression (names, ``.`` into the arguments, comparisons,
``and`` / ``or`` / ``not``, ``in`` a tuple of constants), compiled once.

This module imports nothing of the testkit.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.machines import journal as _journal  # noqa: F401  (registers the effect journal.append)
from mas.runtime.machines.effects import Interpreter
from mas.runtime.machines.spec import Machine

#: From the most permissive answer to the strictest; the answer of a set is the strictest one given.
STRICTNESS = ("allow", "hold", "block", "end")
_NONE = object()
_CMP = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

Facts = Mapping[str, Any]


def _params(machine: Machine, facts: Facts) -> tuple | None:
    """The numbers a table declares in ``params``, read from the fact ``params`` (a mapping name -> number) when the
    host that offers the event gives one; a table that asks for none, or a host that gives none, leaves the defaults."""
    given = facts.get("params")
    if not machine.params or not isinstance(given, Mapping):
        return None
    return machine.params_for(**{p: given[p] for p in machine.params if p in given})


@dataclass(frozen=True)
class HookContext:
    """What an effect of a table on a hook is given: the facts of the event and the services of the agent (a journal
    store, say)."""

    facts: Facts
    services: Mapping[str, Any] = field(default_factory=dict)


def compile_when(expr: str) -> Callable[[Facts], bool]:
    """The predicate of a ``when`` expression over the facts of an event. A fact that is missing, or compared with
    something it cannot be compared with, makes the input not match (never an error in the middle of a turn)."""
    tree = ast.parse(expr.strip(), mode="eval").body
    fn = _build(tree, expr)

    def match(facts: Facts) -> bool:
        try:
            return bool(fn(facts))
        except (TypeError, KeyError, AttributeError):
            return False

    return match


def _build(node: ast.expr, src: str) -> Callable[[Facts], Any]:
    if isinstance(node, ast.Constant):
        value = node.value
        return lambda f: value
    if isinstance(node, ast.Tuple):
        items = tuple(_build(e, src) for e in node.elts)
        return lambda f: tuple(i(f) for i in items)
    if isinstance(node, ast.Name):
        name = node.id
        return lambda f: f.get(name)
    if isinstance(node, ast.Attribute):
        base, attr = _build(node.value, src), node.attr

        def read(f: Facts) -> Any:
            holder = base(f)
            return holder.get(attr) if isinstance(holder, Mapping) else None

        return read
    if isinstance(node, ast.BoolOp):
        parts = [_build(v, src) for v in node.values]
        if isinstance(node.op, ast.And):
            return lambda f: all(p(f) for p in parts)
        return lambda f: any(p(f) for p in parts)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _build(node.operand, src)
        return lambda f: not inner(f)
    if isinstance(node, ast.Compare):
        operands = [_build(node.left, src), *(_build(c, src) for c in node.comparators)]
        ops = [_CMP[type(o)] for o in node.ops if type(o) in _CMP]
        if len(ops) != len(node.ops):
            raise ValueError(f"{src!r}: a comparison this subset does not have")

        def compare(f: Facts) -> bool:
            left = operands[0](f)
            for op, nxt in zip(ops, operands[1:], strict=True):
                right = nxt(f)
                if not op(left, right):
                    return False
                left = right
            return True

        return compare
    raise ValueError(f"{src!r}: {type(node).__name__} is not allowed in a when")


class PolicySet:
    """The tables standing on the hooks of one agent, and the state of each. One set serves one kernel."""

    def __init__(self, machines: Iterable[Machine] = (), services: Mapping[str, Any] | None = None) -> None:
        self.services: Mapping[str, Any] = dict(services or {})
        self._run: dict[str, Interpreter] = {}
        self.tables: dict[str, Machine] = {}
        self.states: dict[str, tuple] = {}
        self._on: dict[str, list[tuple[Machine, list[tuple[str, Callable[[Facts], bool]]]]]] = {}
        for m in machines:
            self.add(m)

    def add(self, machine: Machine) -> None:
        if machine.name in self.tables:
            raise ValueError(f"two policy tables are called {machine.name}")
        picks: dict[str, list[tuple[str, Callable[[Facts], bool]]]] = {}
        by_name = {i.name: i for i in machine.inputs}
        for src, dst, _answers in machine.vetoes:
            inp = by_name[dst.partition(".")[2]]
            picks.setdefault(src, []).append((inp.name, compile_when(inp.when or "True")))
        if not picks:
            raise ValueError(f"{machine.name}: it vetoes no transition, so nothing offers it a call")
        if machine.effects:
            self._run[machine.name] = Interpreter(machine)  # an effect nobody registered is refused here, not mid-turn
        self.tables[machine.name] = machine
        self.states[machine.name] = machine.initial()
        for event, inputs in picks.items():
            self._on.setdefault(event, []).append((machine, inputs))

    def offer(self, event: str, facts: Facts) -> str:
        """Offer an event to every table that has an input for it. Returns the strictest answer given, or ``""`` when
        no table spoke (the caller then applies no rule of this set)."""
        best = -1
        for machine, inputs in self._on.get(event, ()):
            for name, match in inputs:
                if match(facts):
                    params = _params(machine, facts)
                    if machine.name in self._run:  # the table asks effects: run it to completion
                        nxt, outs, _ran = self._run[machine.name].step(
                            self.states[machine.name], name, HookContext(facts, self.services), params
                        )
                    else:
                        nxt, out, _ok = machine.run(self.states[machine.name], name, params)
                        outs = [out]
                    self.states[machine.name] = nxt
                    best = max([best, *(STRICTNESS.index(o) for o in outs if o in STRICTNESS)])
                    break  # the inputs of a table for one event exclude each other: the first that matches is it
        return STRICTNESS[best] if best >= 0 else ""

    def encode(self) -> dict[str, dict[str, Any]]:
        return {n: self.tables[n].encode(s) for n, s in self.states.items()}

    def decode(self, data: Mapping[str, Mapping[str, Any]]) -> None:
        """Put back what :meth:`encode` gave. A table the checkpoint has no state for starts at its initial state; a
        state for a table this set does not have is refused (it would be dropped silently)."""
        extra = set(data) - set(self.tables)
        if extra:
            raise ValueError(f"the checkpoint has the state of {sorted(extra)}, which are not tables of this agent")
        for name, table in self.tables.items():
            self.states[name] = table.decode(data[name]) if name in data else table.initial()
