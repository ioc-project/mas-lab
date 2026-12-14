#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A Mealy machine as data: the spec a piece of MAS Lab is checked against and a graph is exported from.

A machine has **variables** with finite domains (its state is one value for each), **inputs**, and **rules**. A rule
says: for this input, when the guard holds, the next value of each variable it sets, the output, and whether the input
is *accepted* (a refused input leaves the state alone and says so). An **observation** names the variables the real
object lets us see; that is what the real object's state is compared with.

Guards, updates and outputs are small expressions (Python syntax, a safe subset: names, numbers, strings, ``and`` /
``or`` / ``not``, comparisons, ``+`` ``-``, ``a if c else b``). They are read here and evaluated by
:mod:`mas.testkit.machines.export`, so the table is the one source of both.

The module imports nothing of the runtime: a table can be read, exported and compared without the code it describes.
"""

from __future__ import annotations

import ast
import operator
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

State = tuple[Any, ...]

_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub}


def parse(expr: str) -> ast.expr:
    """The syntax tree of an expression, refused when it uses anything outside the subset."""
    tree = ast.parse(expr.strip(), mode="eval").body
    for node in ast.walk(tree):
        ok = (
            ast.BoolOp,
            ast.And,
            ast.Or,
            ast.UnaryOp,
            ast.Not,
            ast.USub,
            ast.BinOp,
            ast.Add,
            ast.Sub,
            ast.Compare,
            ast.Eq,
            ast.NotEq,
            ast.Lt,
            ast.LtE,
            ast.Gt,
            ast.GtE,
            ast.Name,
            ast.Load,
            ast.Constant,
            ast.IfExp,
        )
        if not isinstance(node, ok):
            raise ValueError(f"{expr!r}: {type(node).__name__} is not allowed in a machine expression")
    return tree


def evaluate(expr: str, env: Mapping[str, Any]) -> Any:
    return _eval(parse(expr), env)


def _eval(node: ast.expr, env: Mapping[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in ("True", "False"):
            return node.id == "True"
        return env[node.id]
    if isinstance(node, ast.BoolOp):
        values = (_eval(v, env) for v in node.values)
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.UnaryOp):
        value = _eval(node.operand, env)
        return (not value) if isinstance(node.op, ast.Not) else -value
    if isinstance(node, ast.BinOp):
        return _BIN[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        for op, right_node in zip(node.ops, node.comparators, strict=True):
            right = _eval(right_node, env)
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body, env) if _eval(node.test, env) else _eval(node.orelse, env)
    raise ValueError(f"cannot evaluate {type(node).__name__}")


@dataclass(frozen=True)
class Var:
    """A state variable: its name, the finite set of values it takes, and the one it starts at."""

    name: str
    domain: tuple[Any, ...]
    init: Any


@dataclass(frozen=True)
class Input:
    """An input the machine takes.

    ``event``: the name the real system gives it (a kernel event class), when several inputs are one kind of event.
    ``where``: the states the kit feeds it in (an expression); elsewhere it is *out of scope*, not forbidden.
    ``driven``: false when the spec has the input but the kit has no way to feed it to the real object yet.
    """

    name: str
    event: str = ""
    where: str = "True"
    driven: bool = True
    doc: str = ""
    spec: tuple[str, ...] = ()
    """The rows of the written spec this input implements (``kernel-invariants#4``); a rule of it that names none
    takes these. ``machines.spec`` checks the names against the documents."""


@dataclass(frozen=True)
class Rule:
    """One transition: for ``input`` where ``guard`` holds, set the variables in ``set`` and say ``out``.

    ``accepted`` false is a refusal: the real object must say so and leave its state as it was.
    ``via`` is the values of the first variable crossed inside the step, between the before value and the after
    value (the scheduler passes through phases that no step rests in).
    """

    input: str
    guard: str = "True"
    set: Mapping[str, str] = field(default_factory=dict)
    out: str = "''"
    accepted: bool = True
    via: tuple[str, ...] = ()
    spec: tuple[str, ...] = ()
    """The rows of the written spec this rule implements; empty means the rows of its input."""


@dataclass(frozen=True)
class Move:
    """What the table says one input does in one state."""

    state: State
    out: str
    accepted: bool
    via: tuple[str, ...]


@dataclass
class Graph:
    """The reachable states of a machine and the edges between them (``edges`` index ``states``)."""

    states: list[State]
    dist: list[int]
    edges: list[tuple[int, str, int, str, bool]]  # (from, input, to, output, accepted)


@dataclass(frozen=True)
class Machine:
    """A Mealy machine: variables, inputs, rules, and which of the variables the real object shows."""

    name: str
    doc: str
    vars: tuple[Var, ...]
    inputs: tuple[Input, ...]
    rules: tuple[Rule, ...]
    observe: tuple[str, ...]
    derived: tuple[tuple[str, str], ...] = ()  # (name, expression): a value read from the variables, also observable

    # ---- states ----
    @property
    def names(self) -> tuple[str, ...]:
        return tuple(v.name for v in self.vars)

    def initial(self) -> State:
        return tuple(v.init for v in self.vars)

    def env(self, state: State) -> dict[str, Any]:
        env = dict(zip(self.names, state, strict=True))
        for name, expr in self.derived:
            env[name] = evaluate(expr, env)
        return env

    def observed(self, state: State) -> dict[str, Any]:
        env = self.env(state)
        return {name: env[name] for name in self.observe}

    def input(self, name: str) -> Input:
        return next(i for i in self.inputs if i.name == name)

    def cites(self, rule: Rule) -> tuple[str, ...]:
        """The spec rows a rule answers to: its own, else its input's."""
        return rule.spec or self.input(rule.input).spec

    # ---- transitions ----
    def in_scope(self, state: State, inp: str) -> bool:
        return bool(evaluate(self.input(inp).where, self.env(state)))

    def enabled(self, state: State, inp: str) -> list[Rule]:
        env = self.env(state)
        return [r for r in self.rules if r.input == inp and evaluate(r.guard, env)]

    def step(self, state: State, inp: str) -> Move:
        """The one move the table gives for ``inp`` in ``state``; an error when there are none or several."""
        rules = self.enabled(state, inp)
        if len(rules) != 1:
            raise ValueError(f"{self.name}: {len(rules)} rules for {inp} in {self.env(state)}")
        rule = rules[0]
        env = self.env(state)
        after = dict(env)
        for var, expr in rule.set.items():
            after[var] = evaluate(expr, env)
        nxt = tuple(after[n] for n in self.names) if rule.accepted else state
        return Move(nxt, str(evaluate(rule.out, env)), rule.accepted, rule.via)

    def all_states(self) -> list[State]:
        out: list[State] = [()]
        for v in self.vars:
            out = [s + (x,) for s in out for x in v.domain]
        return out

    def reachable(self, depth: int | None = None, *, driven_only: bool = False) -> Graph:
        """The states reachable from the initial one in at most ``depth`` steps, and the edges between them."""
        states = [self.initial()]
        index = {states[0]: 0}
        dist = [0]
        edges: list[tuple[int, str, int, str, bool]] = []
        todo = deque([0])
        inputs = [i.name for i in self.inputs if i.driven or not driven_only]
        while todo:
            at = todo.popleft()
            if depth is not None and dist[at] >= depth:
                continue
            for inp in inputs:
                if not self.in_scope(states[at], inp):
                    continue
                move = self.step(states[at], inp)
                if move.state not in index:
                    index[move.state] = len(states)
                    states.append(move.state)
                    dist.append(dist[at] + 1)
                    todo.append(index[move.state])
                edges.append((at, inp, index[move.state], move.out, move.accepted))
        return Graph(states, dist, edges)

    # ---- the table itself ----
    def problems(self) -> list[str]:
        """What is wrong with the table, whatever the code: empty when it is a well formed, total, deterministic one."""
        out: list[str] = []
        names = self.names
        if len(set(names)) != len(names):
            out.append("a variable is declared twice")
        for v in self.vars:
            if v.init not in v.domain:
                out.append(f"{v.name}: initial value {v.init!r} is not in its domain")
        known = set(names) | {n for n, _ in self.derived}
        for n in self.observe:
            if n not in known:
                out.append(f"observe: {n} is neither a variable nor a derived value")
        declared = {i.name for i in self.inputs}
        for r in self.rules:
            if r.input not in declared:
                out.append(f"a rule is for the input {r.input}, which is not declared")
            for var in r.set:
                if var not in names:
                    out.append(f"{r.input}: sets {var}, which is not a variable")
            try:
                for expr in (r.guard, r.out, *r.set.values()):
                    for node in ast.walk(parse(expr)):
                        if isinstance(node, ast.Name) and node.id not in known | {"True", "False"}:
                            out.append(f"{r.input}: {node.id} in {expr!r} is not a variable")
            except (SyntaxError, ValueError) as exc:
                out.append(f"{r.input}: {exc}")
        if out:
            return out
        try:  # a state no run reaches is not asked for a rule; the walk stops at the first state that lacks one
            graph = self.reachable()
        except (ValueError, KeyError) as exc:
            return [f"{exc}: there must be exactly one rule for an input in every state it is fed in"]
        for state in graph.states:
            for inp in self.inputs:
                if self.in_scope(state, inp.name):
                    move = self.step(state, inp.name)
                    for var, value in zip(self.vars, move.state, strict=True):
                        if value not in var.domain:
                            out.append(
                                f"{inp.name} in {self.env(state)}: {var.name} becomes {value!r}, outside its domain"
                            )
        return out[:20]
