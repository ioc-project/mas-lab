#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A Mealy machine as a spec that runs: the table is the code.

A machine has **variables** (its state is one value for each), **inputs** and **rules**. A rule says: for this input,
when the guard holds, the next value of each variable it sets, the output, and whether the input is *accepted* (a
refused input leaves the state alone and says so). An **observation** names the variables the real object lets us see.

The spec is a YAML file (``docs/schemas/runtime/machine.schema.yaml``, schema ``machine/v1``) read by :func:`load`.
When a machine is built, each guard, update and output is compiled once into a ready-made closure. Nothing is
generated as Python text and nothing is ``exec``-ed. A step is then a dictionary lookup by input name, the guard
checks, and a new state tuple:

>>> from mas.runtime.machines.spec import load
>>> slot = load("activation")
>>> state, out = step(slot, slot.initial(), "start")
>>> (state, out)
((1, 0), 'begin')

Guards, updates and outputs are small expressions (a safe subset of Python syntax: names, numbers, strings, ``and`` /
``or`` / ``not``, comparisons, ``in`` a tuple of constants, ``+`` ``-``, ``a if c else b``).

The state is a plain tuple, one value per variable in the order they are declared. The host owns it (under its own
lock); the spec is immutable and shared, so one spec serves any number of hosts. A variable declared ``nat`` is a
whole number >= 0 with no upper bound. A bound is used only when a checker walks the graph of states (:meth:`bounded`).

The ids, ledger rows and rollback of the real object stay in the host. The spec decides the control state and the
output symbols only.

This module imports nothing of the testkit.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

State = tuple[Any, ...]
NAT = None  # the domain of a ``nat`` variable: a whole number >= 0, no upper bound
UNBOUNDED = math.inf  # the value of a parameter nobody limits

Fn = Callable[[State, tuple], Any]


# ---------------------------------------------------------------------------------------------------------------------
# expressions
# ---------------------------------------------------------------------------------------------------------------------

_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub}
_ALLOWED = (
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
    ast.In,
    ast.NotIn,
    ast.Tuple,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.IfExp,
)
_MISSING = object()


def parse(expr: str) -> ast.expr:
    """The syntax tree of an expression, refused when it uses anything outside the subset."""
    tree = ast.parse(str(expr).strip(), mode="eval").body
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise ValueError(f"{expr!r}: {type(node).__name__} is not allowed in a machine expression")
        if isinstance(node, ast.Tuple) and not all(isinstance(e, ast.Constant) for e in node.elts):
            raise ValueError(f"{expr!r}: a tuple holds constants only")
    return tree


def names_in(expr: str) -> set[str]:
    return {n.id for n in ast.walk(parse(expr)) if isinstance(n, ast.Name)}


@dataclass(frozen=True)
class Scope:
    """Where the names of an expression are found: a slot of the state, a derived value, a parameter, a constant."""

    index: Mapping[str, int]
    derived: Mapping[str, str] = field(default_factory=dict)
    params: Mapping[str, int] = field(default_factory=dict)
    constants: Mapping[str, Any] = field(default_factory=dict)

    def known(self) -> set[str]:
        return set(self.index) | set(self.derived) | set(self.params) | set(self.constants)


def _const(fn: Fn) -> Any:
    return getattr(fn, "const", _MISSING)


def _constant(value: Any) -> Fn:
    def fn(s: State, p: tuple) -> Any:
        return value

    fn.const = value  # type: ignore[attr-defined]
    return fn


def compile_expr(expr: str, scope: Scope, _cache: dict[str, Fn] | None = None) -> Fn:
    """The closure ``f(state, params)`` of an expression; built once, then only called."""
    return _build(parse(expr), scope, {} if _cache is None else _cache)


def _build(node: ast.expr, sc: Scope, cache: dict[str, Fn]) -> Fn:
    if isinstance(node, ast.Constant):
        return _constant(node.value)
    if isinstance(node, ast.Tuple):
        return _constant(tuple(e.value for e in node.elts))  # type: ignore[attr-defined]
    if isinstance(node, ast.Name):
        name = node.id
        if name in sc.index:
            i = sc.index[name]
            return lambda s, p: s[i]
        if name in sc.derived:
            if name not in cache:
                cache[name] = _build(parse(sc.derived[name]), Scope(sc.index, {}, sc.params, sc.constants), cache)
            return cache[name]
        if name in sc.params:
            j = sc.params[name]
            return lambda s, p: p[j]
        if name in sc.constants:
            return _constant(sc.constants[name])
        raise ValueError(f"{name!r} is neither a variable, a derived value nor a parameter")
    if isinstance(node, ast.BoolOp):
        parts = [_build(v, sc, cache) for v in node.values]
        if isinstance(node.op, ast.And):
            if len(parts) == 2:
                a, b = parts
                return lambda s, p: bool(a(s, p) and b(s, p))
            return lambda s, p: all(f(s, p) for f in parts)
        if len(parts) == 2:
            a, b = parts
            return lambda s, p: bool(a(s, p) or b(s, p))
        return lambda s, p: any(f(s, p) for f in parts)
    if isinstance(node, ast.UnaryOp):
        inner = _build(node.operand, sc, cache)
        if isinstance(node.op, ast.Not):
            return lambda s, p: not inner(s, p)
        return lambda s, p: -inner(s, p)
    if isinstance(node, ast.BinOp):
        left, right = _build(node.left, sc, cache), _build(node.right, sc, cache)
        add = isinstance(node.op, ast.Add)
        rc = _const(right)
        if rc is not _MISSING:
            if add:
                return lambda s, p: left(s, p) + rc
            return lambda s, p: left(s, p) - rc
        fn2 = _BIN[type(node.op)]
        return lambda s, p: fn2(left(s, p), right(s, p))
    if isinstance(node, ast.Compare):
        return _compare(node, sc, cache)
    if isinstance(node, ast.IfExp):
        test, a, b = _build(node.test, sc, cache), _build(node.body, sc, cache), _build(node.orelse, sc, cache)
        return lambda s, p: a(s, p) if test(s, p) else b(s, p)
    raise ValueError(f"cannot compile {type(node).__name__}")


def _compare(node: ast.Compare, sc: Scope, cache: dict[str, Fn]) -> Fn:
    operands = [_build(node.left, sc, cache), *(_build(c, sc, cache) for c in node.comparators)]
    if len(node.ops) == 1:
        op, (a, b) = node.ops[0], operands
        bc = _const(b)
        if isinstance(op, ast.In | ast.NotIn):
            inside = isinstance(op, ast.In)
            return lambda s, p: (a(s, p) in bc) is inside
        cmp = _CMP[type(op)]
        # the common shapes, a variable against a constant, skip one call
        if isinstance(node.left, ast.Name) and node.left.id in sc.index and bc is not _MISSING:
            i = sc.index[node.left.id]
            if isinstance(op, ast.Eq):
                return lambda s, p: s[i] == bc
            if isinstance(op, ast.NotEq):
                return lambda s, p: s[i] != bc
            return lambda s, p: cmp(s[i], bc)
        return lambda s, p: cmp(a(s, p), b(s, p))
    ops = [(type(o), f) for o, f in zip(node.ops, operands[1:], strict=True)]
    first = operands[0]

    def chain(s: State, p: tuple) -> bool:
        left = first(s, p)
        for kind, f in ops:
            right = f(s, p)
            if not _CMP[kind](left, right):
                return False
            left = right
        return True

    return chain


def evaluate(expr: str, env: Mapping[str, Any]) -> Any:
    """An expression read once against a mapping of names (for tools; a machine compiles its own)."""
    names = tuple(env)
    scope = Scope({n: i for i, n in enumerate(names)})
    return compile_expr(expr, scope)(tuple(env[n] for n in names), ())


# ---------------------------------------------------------------------------------------------------------------------
# the data of a machine
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Var:
    """A state variable: its name, the values it takes and the one it starts at.

    ``domain`` is a tuple of values, or ``None`` for a ``nat``: a whole number >= 0, with no upper bound.
    """

    name: str
    domain: tuple[Any, ...] | None
    init: Any

    def holds(self, value: Any) -> bool:
        if self.domain is None:
            return isinstance(value, int) and not isinstance(value, bool) and value >= 0
        return value in self.domain


@dataclass(frozen=True)
class Input:
    """An input the machine takes.

    ``event``: the name the real system gives it (a kernel event class), when several inputs are one kind of event.
    ``where``: the states a checker feeds it in (an expression; ``bound`` is the checker's bound); elsewhere it is
    *out of scope*, not forbidden. It plays no part in a step.
    ``driven``: false when the spec has the input but the kit has no way to feed it to the real object yet.
    ``spec``: the rows of the written spec this input implements (``kernel-invariants#4``).
    """

    name: str
    event: str = ""
    where: str = "True"
    driven: bool = True
    doc: str = ""
    spec: tuple[str, ...] = ()
    # ``when``: what picks this input out of a real event (an expression over the facts of the event, such as
    # ``tool == 'refund' and args.amount > 100``; see :func:`mas.runtime.machines.policy.compile_when`). It plays no
    # part in a step: the host reads it to know which input an event is.
    when: str = ""
    # An internal input: the answer ``answer`` of the effect called ``from_effect`` (see :class:`Effect`).
    from_effect: str = ""
    answer: str = ""


@dataclass(frozen=True)
class Rule:
    """One transition: for ``input`` where ``guard`` holds, set the variables in ``set`` and say ``out``.

    ``accepted`` false is a refusal: the real object must say so and leave its state as it was.
    ``via`` is the values of the first variable crossed inside the step, between the before and after values.
    """

    input: str
    guard: str = "True"
    set: Mapping[str, str] = field(default_factory=dict)
    out: str = "''"
    accepted: bool = True
    via: tuple[str, ...] = ()
    spec: tuple[str, ...] = ()
    do: tuple[str, ...] = ()  # the effects (names declared in ``effects``) the host runs after this rule, in order
    # What the rule says besides its output, written like ``out`` (``'a+b'``, or ``''`` for nothing), for the links of a
    # coupling only: a link may start from one of its words, and a driver never compares it to what the real object
    # sent. A turn that ends without an answer says ``turn_over`` this way.
    signals: str = "''"


@dataclass(frozen=True)
class Carry:
    """A value this machine sends to a machine of another agent, or takes from one, in the ``carried`` bag of a message.

    ``name`` is the field (it travels as ``<machine>.<name>``). ``type`` is ``nat`` (a number, at most ``max``) or
    ``symbol`` (one of ``values``). ``on_send`` is the input the sender feeds when the message leaves; the value is the
    variable ``source`` after that step. ``on_receive`` is the input the receiver feeds when it arrives; the value is
    given to the step as the parameter ``name`` (a ``symbol`` as its position in ``values``)."""

    name: str
    type: str = "nat"
    max: int = 0
    values: tuple[str, ...] = ()
    on_send: str = ""
    source: str = ""
    on_receive: str = ""
    required: bool = False  # a message with carried state and without this field is refused
    unverified: bool = False  # the table treats the value as unverified: an unsigned hop may carry it


@dataclass(frozen=True)
class Property:
    """A property of the whole machine, checked on its graph of states.

    ``kind`` is one of:

    * ``reaches``: from every reachable state a state where ``expr`` holds is reachable (a turn can end);
    * ``invariant``: ``expr`` holds in every reachable state;
    * ``conservation``: what is held and what is spent always add up to what was granted (``parts: [a, b]``,
      ``total: c`` in a file; read as the invariant ``a + b == c``): units are neither created nor lost;
    * ``transition``: ``expr`` holds on every accepted step where ``when`` holds. Besides the variables, ``expr`` and
      ``when`` see ``next_<variable>`` (the value after the step), ``input`` and ``out``.
    """

    name: str
    kind: str
    expr: str
    when: str = "True"
    doc: str = ""
    spec: tuple[str, ...] = ()


@dataclass(frozen=True)
class Move:
    """What the spec says one input does in one state."""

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


class OutsideDomain(ValueError):
    """A rule sets a variable to a value outside its domain (a counter below zero, a word the variable never takes)."""


class Refusal(Exception):
    """An input no rule of the spec takes in this state (the spec is not total there)."""


def _plan_rule(rule: Rule, names: dict[str, int], scope: Scope, cache: dict[str, Fn]) -> tuple:
    guard = compile_expr(rule.guard, scope, cache)
    gc = _const(guard)
    updates = tuple((names[v], compile_expr(e, scope, cache)) for v, e in rule.set.items())
    out = compile_expr(rule.out, scope, cache)
    return (None if gc is True else guard, _update(updates) if rule.accepted else None, out, rule.accepted, rule)


def _signals_of(rule: Rule, scope: Scope, cache: dict[str, Fn]) -> Fn | None:
    return None if rule.signals.strip() == "''" else compile_expr(rule.signals, scope, cache)


def _update(updates: tuple[tuple[int, Fn], ...]) -> Fn | None:
    """One closure that gives the next state tuple (every value is read from the state before the step)."""
    if not updates:
        return None
    if len(updates) == 1:
        ((i, f),) = updates
        j = i + 1
        return lambda s, p: (*s[:i], f(s, p), *s[j:])

    def many(s: State, p: tuple) -> State:
        nxt = list(s)
        for i, f in updates:
            nxt[i] = f(s, p)
        return tuple(nxt)

    return many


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
    params: tuple[str, ...] = ()  # numbers the host gives a step (a limit); in a bounded walk each is the bound
    properties: tuple[Property, ...] = ()
    check_bound: int = 2  # the bound a checker walks a ``nat`` machine with when nobody says another
    bound: int | None = None  # set by :meth:`bounded`
    schema: str = "machine/v1"
    # Who feeds the inputs no link drives: ``(who, (input, ...))``; ``who`` names a plugin API or a host-only source.
    external: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Wires this machine takes part in: ``("machine.output", "machine.input")``, one end being this machine. The output
    # side owns the sync and the input side joins it, so the joiner needs the owner: what a machine needs is derived
    # from its links, never written. A link that closes a loop is marked ``feedback``: it is left out of the needs.
    links: tuple[tuple[str, str], ...] = ()
    feedback: tuple[tuple[str, str], ...] = ()  # the links (a subset of ``links`` and ``vetoes``) that close a loop
    # The same, as a veto: ``("machine.offer", "machine.input", (answers,))``. The owner offers the transition before it
    # happens; the input answers one of ``answers`` (allow < hold < block < end, the strictest wins) and the owner takes
    # the answer. ``offers`` names the transitions this machine offers to be vetoed.
    vetoes: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    offers: tuple[tuple[str, str, tuple[str, ...]], ...] = ()  # (name, doc, answers a joiner may give)
    carries: tuple[Carry, ...] = ()  # what this machine sends to, and takes from, a machine of another agent
    pools: tuple[
        tuple[str, str], ...
    ] = ()  # the links (a subset of ``links``) that draw on a counter this machine conserves
    brought_by: tuple[str, ...] = ()  # the plugin kinds whose wiring brings this machine into a coupling
    # The effects the table may call: ``(local name, effect name, (answers,))``. An effect is shared Python registered
    # by name (``mas.runtime.machines.effects``); the answer it returns is fed back as an internal input.
    effects: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    # What the table is told when the executor of a command returned / raised: ``(effect name, input)``, from the
    # ``on_return`` and ``on_raise`` of the effect entry. No entry: the table is told nothing (a raise is kept and
    # raised when the run is over).
    on_return: tuple[tuple[str, str], ...] = ()
    on_raise: tuple[tuple[str, str], ...] = ()
    version: str = ""  # optional ``version:`` of the file, free text, carried in ``machines_loaded``
    sha256: str = ""  # of the canonical form of the file (parsed, keys sorted): reformatting does not change it
    _plan: dict[str, tuple] = field(init=False, repr=False, compare=False, default_factory=dict)
    _said: dict[int, Fn] = field(init=False, repr=False, compare=False, default_factory=dict)
    _scope: Scope = field(init=False, repr=False, compare=False, default=None)  # type: ignore[assignment]
    _defaults: tuple = field(init=False, repr=False, compare=False, default=())
    _where: dict[str, Fn] = field(init=False, repr=False, compare=False, default_factory=dict)
    _derived_fns: tuple = field(init=False, repr=False, compare=False, default=())

    def __post_init__(self) -> None:
        names = {v.name: i for i, v in enumerate(self.vars)}
        if len(names) != len(self.vars):
            raise ValueError(f"{self.name}: a variable is declared twice")
        consts: dict[str, Any] = {"bound": self.bound} if self.bound is not None else {}
        scope = Scope(names, dict(self.derived), {p: i for i, p in enumerate(self.params)}, consts)
        cache: dict[str, Fn] = {}
        plan: dict[str, list[tuple]] = {i.name: [] for i in self.inputs}
        said: dict[int, Fn] = {}
        for r in self.rules:
            if r.input not in plan:
                raise ValueError(f"{self.name}: a rule is for the input {r.input}, which is not declared")
            for v in r.set:
                if v not in names:
                    raise ValueError(f"{self.name}: {r.input} sets {v}, which is not a variable")
            plan[r.input].append(_plan_rule(r, names, scope, cache))
            if (fn := _signals_of(r, scope, cache)) is not None:
                said[id(r)] = fn
        known = scope.known() | {"bound"}
        for n in self.observe:
            if n not in known:
                raise ValueError(f"{self.name}: observe: {n} is neither a variable nor a derived value")
        where = {}
        for i in self.inputs:
            if self.bound is None and "bound" in names_in(i.where):
                where[i.name] = _needs_bound(self.name, i.name)
            else:
                where[i.name] = compile_expr(i.where, scope, cache)
        defaults = tuple(self.bound if self.bound is not None else UNBOUNDED for _ in self.params)
        derived_fns = tuple((n, compile_expr(n, scope, cache)) for n, _ in self.derived)
        object.__setattr__(self, "_plan", {k: tuple(v) for k, v in plan.items()})
        object.__setattr__(self, "_said", said)
        object.__setattr__(self, "_scope", scope)
        object.__setattr__(self, "_defaults", defaults)
        object.__setattr__(self, "_where", where)
        object.__setattr__(self, "_derived_fns", derived_fns)

    # ---- states ----
    @property
    def names(self) -> tuple[str, ...]:
        return tuple(v.name for v in self.vars)

    def initial(self) -> State:
        return tuple(v.init for v in self.vars)

    def env(self, state: State) -> dict[str, Any]:
        env = dict(zip(self.names, state, strict=True))
        for name, fn in self._derived_fns:
            env[name] = fn(state, self._defaults)
        return env

    def observed(self, state: State) -> dict[str, Any]:
        env = self.env(state)
        return {name: env[name] for name in self.observe}

    def input(self, name: str) -> Input:
        return next(i for i in self.inputs if i.name == name)

    def cites(self, rule: Rule) -> tuple[str, ...]:
        """The spec rows a rule answers to: its own, else its input's."""
        return rule.spec or self.input(rule.input).spec

    # ---- checkpoints, from the variables ----
    def encode(self, state: State) -> dict[str, Any]:
        """The state as a plain mapping (variable name -> value), for a checkpoint."""
        return dict(zip(self.names, state, strict=True))

    def decode(self, data: Mapping[str, Any]) -> State:
        """The state of a checkpoint; refused when a variable is missing, unknown or outside its domain."""
        extra = set(data) - set(self.names)
        if extra:
            raise ValueError(f"{self.name}: a checkpoint has {sorted(extra)}, which are not variables")
        out = []
        for v in self.vars:
            if v.name not in data:
                raise ValueError(f"{self.name}: a checkpoint lacks {v.name}")
            if not v.holds(data[v.name]):
                raise ValueError(f"{self.name}: {v.name} = {data[v.name]!r} is outside its domain")
            out.append(data[v.name])
        return tuple(out)

    # ---- the engine ----
    def params_for(self, **values: Any) -> tuple:
        """The parameter tuple of a step: ``None`` (or absent) means no limit."""
        bad = set(values) - set(self.params)
        if bad:
            raise ValueError(f"{self.name}: no parameter {sorted(bad)}")
        return tuple(UNBOUNDED if values.get(p) is None else values[p] for p in self.params)

    def run(self, state: State, inp: str, params: tuple | None = None) -> tuple[State, str, bool]:
        """One step: ``(next state, output, accepted)``. The first rule whose guard holds is taken.

        This is the fast path; :meth:`problems` has already checked that exactly one rule holds in every state
        that can be reached, so the first is the only one.
        """
        p = self._defaults if params is None else params
        for guard, update, out, accepted, _rule in self._plan[inp]:
            if guard is None or guard(state, p):
                nxt = state if update is None else update(state, p)
                said = out(state, p)
                if _observer is not None:  # one global read when nobody listens; nothing is built
                    _observer(self, inp, state, nxt, said, accepted)
                return nxt, said, accepted
        raise Refusal(f"{self.name}: no rule for {inp} in {self.env(state)}")

    def signals(self, state: State, inp: str, params: tuple | None = None) -> tuple[str, ...]:
        """What the rule :meth:`run` takes for ``inp`` in ``state`` says besides its output (mostly nothing)."""
        p = self._defaults if params is None else params
        for guard, _update, _out, _accepted, rule in self._plan[inp]:
            if guard is None or guard(state, p):
                fn = self._said.get(id(rule))
                return tuple(w for w in str(fn(state, p)).split("+") if w) if fn is not None else ()
        return ()

    def fire(self, state: State, inp: str, params: tuple | None = None) -> tuple[State, str, bool, tuple[str, ...]]:
        """:meth:`run`, and the effects (``do``) of the rule taken: what an interpreter that runs effects reads."""
        p = self._defaults if params is None else params
        for guard, update, out, accepted, rule in self._plan[inp]:
            if guard is None or guard(state, p):
                nxt = state if update is None else update(state, p)
                said = out(state, p)
                if _observer is not None:
                    _observer(self, inp, state, nxt, said, accepted)
                return nxt, said, accepted, rule.do
        raise Refusal(f"{self.name}: no rule for {inp} in {self.env(state)}")

    def _take(self, state: State, inp: str) -> tuple[State, str, bool]:
        """:meth:`run` without the observer: what the checker's walk uses (looking at a state is not taking a step)."""
        for guard, update, out, accepted, _rule in self._plan[inp]:
            if guard is None or guard(state, self._defaults):
                return (
                    (state if update is None else update(state, self._defaults)),
                    out(state, self._defaults),
                    accepted,
                )
        raise Refusal(f"{self.name}: no rule for {inp} in {self.env(state)}")

    # ---- transitions, as a checker reads them ----
    def in_scope(self, state: State, inp: str) -> bool:
        return bool(self._where[inp](state, self._defaults))

    def enabled(self, state: State, inp: str) -> list[Rule]:
        p = self._defaults
        return [rule for guard, _u, _o, _a, rule in self._plan[inp] if guard is None or guard(state, p)]

    def step(self, state: State, inp: str) -> Move:
        """The one move the spec gives for ``inp`` in ``state``; an error when there are none or several."""
        rules = self.enabled(state, inp)
        if len(rules) != 1:
            raise ValueError(f"{self.name}: {len(rules)} rules for {inp} in {self.env(state)}")
        nxt, out, accepted = self._take(state, inp)
        return Move(nxt, str(out), accepted, rules[0].via)

    def bounded(self, n: int | None = None) -> Machine:
        """The same spec with every ``nat`` counter capped at ``n`` (default ``check_bound``), for a checker's walk.

        A parameter (a limit) is the bound too. The real object has no such cap; it is the walk that does.
        """
        n = self.check_bound if n is None else n
        vars_ = tuple(Var(v.name, tuple(range(n + 1)), v.init) if v.domain is None else v for v in self.vars)
        return replace(self, vars=vars_, bound=n)

    def reachable(self, depth: int | None = None, *, driven_only: bool = False) -> Graph:
        """The states reachable from the initial one in at most ``depth`` steps, and the edges between them."""
        if any(v.domain is None for v in self.vars):
            raise ValueError(f"{self.name}: a nat has no end; walk {self.name}.bounded() instead")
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
                for var, value in zip(self.vars, move.state, strict=True):
                    if not var.holds(value):
                        raise OutsideDomain(
                            f"{inp} in {self.env(states[at])}: {var.name} becomes {value!r}, outside its domain"
                        )
                if move.state not in index:
                    index[move.state] = len(states)
                    states.append(move.state)
                    dist.append(dist[at] + 1)
                    todo.append(index[move.state])
                edges.append((at, inp, index[move.state], move.out, move.accepted))
        return Graph(states, dist, edges)

    def dead_rules(self) -> list[str]:
        """The rules that can never fire: no state the machine reaches, with the input in scope, enables them.

        A rule nobody can reach is a statement nobody can test, so it is either wrong or leftover. Each is named by
        its input, its place among the rules of that input and its guard. Read on the walk ``problems`` reads (a
        counter capped at the bound), so a rule that only a counter above the bound enables is dead for the walk too.
        """
        walk = self.bounded() if any(v.domain is None for v in self.vars) else self
        live: set[int] = set()
        for state in walk.reachable().states:
            for inp in walk.inputs:
                if walk.in_scope(state, inp.name):
                    live.update(id(rule) for rule in walk.enabled(state, inp.name))
        placed: dict[str, int] = {}
        dead = []
        for rule in walk.rules:
            placed[rule.input] = placed.get(rule.input, 0) + 1
            if id(rule) not in live:
                dead.append(f"{rule.input} (rule {placed[rule.input]}): {rule.guard or 'always'}")
        return dead

    # ---- the spec itself ----
    def problems(self) -> list[str]:
        """What is wrong with the spec, whatever the code: empty when it is well formed, total and deterministic."""
        out: list[str] = []
        out += self._wiring_problems()
        out += self._effect_problems()
        out += self._carry_problems()
        known = self._scope.known() | {"True", "False"}
        for v in self.vars:
            if v.domain is not None and v.init not in v.domain:
                out.append(f"{v.name}: initial value {v.init!r} is not in its domain")
            if v.domain is None and not v.holds(v.init):
                out.append(f"{v.name}: a nat starts at a whole number >= 0, not {v.init!r}")
        for r in self.rules:
            try:
                for expr in (r.guard, r.out, r.signals, *r.set.values()):
                    for n in names_in(expr) - known:
                        out.append(f"{r.input}: {n} in {expr!r} is not a variable")
            except (SyntaxError, ValueError) as exc:
                out.append(f"{r.input}: {exc}")
        for prop in self.properties:
            out += _property_shape(self, prop)
        if out:
            return out
        walk = self.bounded() if any(v.domain is None for v in self.vars) else self
        try:  # a state no run reaches is not asked for a rule; the walk stops at the first state that lacks one
            walk.reachable()
        except OutsideDomain as exc:
            return [str(exc)]
        except (ValueError, KeyError, Refusal) as exc:
            return [f"{exc}: there must be exactly one rule for an input in every state it is fed in"]
        return out[:20]

    def _carry_problems(self) -> list[str]:
        """What is wrong with what the machine carries between agents: a field with no way to send or to take it, an
        input or variable that is not there, a number with no maximum, a symbol with no values."""
        out: list[str] = []
        inputs = {i.name for i in self.inputs}
        variables = {v.name for v in self.vars}
        for c in self.carries:
            where = f"carries {c.name}"
            if c.type not in ("nat", "symbol"):
                out.append(f"{where}: type must be nat or symbol, not {c.type!r}")
            if c.type == "nat" and c.max < 1:
                out.append(f"{where}: a nat says its max")
            if c.type == "symbol" and not c.values:
                out.append(f"{where}: a symbol says its values")
            if not (c.on_send or c.on_receive):
                out.append(f"{where}: it must be sent (on_send) or taken (on_receive)")
            for role, inp in (("on_send", c.on_send), ("on_receive", c.on_receive)):
                if inp and inp not in inputs:
                    out.append(f"{where}: {role} names {inp!r}, which is not an input")
            if c.on_send and (c.source or c.name) not in variables:
                out.append(f"{where}: the value is read from {(c.source or c.name)!r}, which is not a variable")
            if c.on_receive and c.name not in self.params:
                out.append(f"{where}: the receiving step reads it as the parameter {c.name!r}; declare it in params")
        return out

    def _effect_problems(self) -> list[str]:
        """What is wrong with the effects and hooks the file states: a ``do`` of an effect not declared, an internal
        input of an answer the effect cannot give, an effect with no answers that something waits for, a ``when`` that
        does not read, a rule of a hook input that says something the hook does not allow."""
        from mas.runtime.machines.policy import compile_when

        out: list[str] = []
        declared = {local: answers for local, _eff, answers in self.effects}
        known_inputs = {i.name for i in self.inputs}
        for told, effects_told in (("on_return", self.on_return), ("on_raise", self.on_raise)):
            for eff, inp in effects_told:
                if inp not in known_inputs:
                    out.append(f"{eff}: {told} names {inp!r}, which is not an input of this table")
        veto_of = {dst.partition(".")[2]: (src, answers) for src, dst, answers in self.vetoes}
        for src, dst, answers in self.vetoes:
            if not answers:
                out.append(f"veto {src} -> {dst}: it must say which answers it may give")
            if dst.partition(".")[2] not in {i.name for i in self.inputs}:
                out.append(f"veto {src} -> {dst}: {self.name} has no input {dst.partition('.')[2]!r}")
        for i in self.inputs:
            if i.from_effect:
                if i.from_effect not in declared:
                    out.append(f"{i.name}: from {i.from_effect}, which is not an effect of this table")
                elif i.answer not in declared[i.from_effect]:
                    out.append(f"{i.name}: {i.from_effect} never answers {i.answer!r}")
            elif i.answer:
                out.append(f"{i.name}: an answer is named but no effect (from:)")
            if i.when:
                try:
                    compile_when(i.when)
                except ValueError as exc:
                    out.append(f"{i.name}: when: {exc}")
        for r in self.rules:
            out += [f"{r.input}: do {d}, which is not an effect of this table" for d in r.do if d not in declared]
        if veto_of:
            from mas.runtime.machines.coupling import outputs  # lazy: coupling imports this module

            for r in self.rules:
                if r.input not in veto_of:
                    continue
                src, allowed = veto_of[r.input]
                said = set(outputs(replace(self, rules=(r,)))) - {""}
                bad = said - set(allowed)
                if bad:
                    out.append(f"{r.input}: says {sorted(bad)} but the veto {src} allows {sorted(allowed)}")
        return out

    def _wiring_problems(self) -> list[str]:
        """What is wrong with the wiring the file states: an input of another machine, a link that does not touch
        this machine, a link to a machine it has no relation to, an input fed by two sources."""
        out: list[str] = []
        names = {i.name for i in self.inputs}
        seen: dict[str, str] = {}
        for who, inputs in self.external:
            for n in inputs:
                if n not in names:
                    out.append(f"external {who}: {n} is not an input")
                elif n in seen:
                    out.append(f"{n}: fed by two sources ({seen[n]}, {who})")
                seen[n] = who
        for src, dst in self.links:
            ends = [src.partition(".")[0], dst.partition(".")[0]]
            if "." not in src or "." not in dst:
                out.append(f"link {src} -> {dst}: write machine.output and machine.input")
            elif self.name not in ends:
                out.append(f"link {src} -> {dst}: a link is written in the file of one of its two machines")
            elif ends[0] == ends[1]:
                out.append(f"link {src} -> {dst}: a machine is not linked to itself")
            if dst.partition(".")[0] == self.name and dst.partition(".")[2] not in names:
                out.append(f"link {src} -> {dst}: {self.name} has no input {dst.partition('.')[2]!r}")
        for src, dst, _answers in self.vetoes:
            if "." not in src or dst.partition(".")[0] != self.name or src.partition(".")[0] == self.name:
                out.append(
                    f"veto {src} -> {dst}: written in the file of the machine that answers, from another machine"
                )
        known = {(s_, d_) for s_, d_ in self.links} | {(s_, d_) for s_, d_, _ in self.vetoes}
        out += [
            f"feedback {s_} -> {d_}: it is not a link of this machine"
            for s_, d_ in self.feedback
            if (s_, d_) not in known
        ]
        return out

    def check(self) -> Machine:
        """This machine when it has no problem; an error naming them when it has (what a loader calls)."""
        bad = self.problems()
        if bad:
            raise ValueError(f"machine {self.name} breaks a rule: " + "; ".join(bad[:5]))
        return self


def _needs_bound(machine: str, inp: str) -> Fn:
    def fn(s: State, p: tuple) -> Any:
        raise ValueError(f"{machine}: the scope of {inp} needs a bound; walk {machine}.bounded()")

    return fn


def step(machine: Machine, state: State, inp: str, **params: Any) -> tuple[State, str]:
    """The pure function of the engine: ``(spec, state, input) -> (state, output)``.

    A refused input gives the state back as it was, and the output the spec says (often ``refuse``).
    """
    nxt, out, _ = machine.run(state, inp, machine.params_for(**params) if params else None)
    return nxt, out


# ---------------------------------------------------------------------------------------------------------------------
# properties of the whole machine
# ---------------------------------------------------------------------------------------------------------------------

PROPERTY_KINDS = ("reaches", "invariant", "transition", "conservation")

#: What a table that vetoes a transition may answer, from the mildest to the strictest.
ANSWERS = ("allow", "hold", "block", "end")


def _property_scope(m: Machine) -> Scope:
    n = len(m.vars)
    index = {v.name: i for i, v in enumerate(m.vars)}
    index.update({f"next_{v.name}": n + i for i, v in enumerate(m.vars)})
    index["input"], index["out"] = 2 * n, 2 * n + 1
    return Scope(index, dict(m.derived))


def _property_shape(m: Machine, prop: Property) -> list[str]:
    if prop.kind not in PROPERTY_KINDS:
        return [f"property {prop.name}: kind {prop.kind!r} is not one of {', '.join(PROPERTY_KINDS)}"]
    known = _property_scope(m).known() | {"True", "False"}
    out = []
    try:
        for expr in (prop.expr, prop.when):
            out += [f"property {prop.name}: {n} in {expr!r} is not a variable" for n in names_in(expr) - known]
    except (SyntaxError, ValueError) as exc:
        out.append(f"property {prop.name}: {exc}")
    return out


def check_properties(machine: Machine, depth: int | None = None) -> list[str]:
    """Every property of the machine that its graph of states breaks, with a witness; empty when it keeps them all.

    A ``nat`` machine is walked with its ``check_bound``; the properties say nothing about how big a counter is.
    """
    m = machine.bounded() if any(v.domain is None for v in machine.vars) else machine
    graph = m.reachable(depth)
    scope = _property_scope(m)
    cache: dict[str, Fn] = {}
    blank = (None,) * len(m.vars)
    bad: list[str] = []
    for prop in m.properties:
        expr = compile_expr(prop.expr, scope, cache)
        when = compile_expr(prop.when, scope, cache)
        if prop.kind in ("invariant", "conservation"):
            for st in graph.states:
                if not expr(st + blank + (None, None), ()):
                    bad.append(f"{m.name}: {prop.name} fails in {m.env(st)}")
                    break
        elif prop.kind == "reaches":
            back: dict[int, set[int]] = {}
            for src, _, dst, _, ok in graph.edges:
                if ok:
                    back.setdefault(dst, set()).add(src)
            good = {i for i, st in enumerate(graph.states) if expr(st + blank + (None, None), ())}
            todo = list(good)
            while todo:
                for src in back.get(todo.pop(), ()):
                    if src not in good:
                        good.add(src)
                        todo.append(src)
            bad += [
                f"{m.name}: {prop.name} fails from {m.env(graph.states[i])}"
                for i in range(len(graph.states))
                if i not in good
            ][:3]
        else:
            for src, inp, dst, out, ok in graph.edges:
                if not ok:
                    continue
                row = graph.states[src] + graph.states[dst] + (inp, out)
                if when(row, ()) and not expr(row, ()):
                    bad.append(f"{m.name}: {prop.name} fails on {inp} in {m.env(graph.states[src])} (says {out!r})")
                    break
    return bad


# ---------------------------------------------------------------------------------------------------------------------
# reading a spec
# ---------------------------------------------------------------------------------------------------------------------

_TOP = {
    "schema",
    "name",
    "version",
    "doc",
    "params",
    "check_bound",
    "vars",
    "derived",
    "observe",
    "inputs",
    "rules",
    "properties",
    "external",
    "links",
    "brought_by",
    "effects",
    "offers",
    "carries",
}


def _strs(value: Any) -> tuple[str, ...]:
    if value in (None, ""):
        return ()
    return (str(value),) if isinstance(value, str) else tuple(str(v) for v in value)


def canonical_sha256(data: Mapping[str, Any]) -> str:
    """The digest of a machine file as parsed: sorted keys, no layout, so a comment or a reflow keeps it."""
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def from_dict(data: Mapping[str, Any]) -> Machine:
    """A machine from the mapping a ``machine/v1`` file holds. The first error is named; nothing is guessed."""
    if data.get("schema") != "machine/v1":
        raise ValueError(f"schema must be 'machine/v1', not {data.get('schema')!r}")
    extra = set(data) - _TOP
    if extra:
        raise ValueError(f"unknown keys {sorted(extra)}")
    name = str(data.get("name", ""))
    if not name:
        raise ValueError("a machine has a name")
    variables = []
    for vname, body in dict(data.get("vars") or {}).items():
        dom = body.get("domain")
        domain = NAT if dom == "nat" else tuple(dom)
        variables.append(Var(str(vname), domain, body["init"]))
    inputs = []
    for iname, body in dict(data.get("inputs") or {}).items():
        body = body or {}
        inputs.append(
            Input(
                str(iname),
                str(body.get("event", "")),
                str(body.get("where", "True")),
                bool(body.get("driven", True)),
                str(body.get("doc", "")),
                _strs(body.get("spec")),
                str(body.get("when", "")),
                str((body.get("from") or "")),
                str(body.get("answer", "")),
            )
        )
    rules = tuple(
        Rule(
            str(r["input"]),
            str(r.get("guard", "True")),
            {str(k): str(v) for k, v in dict(r.get("set") or {}).items()},
            str(r.get("out", "''")),
            bool(r.get("accepted", True)),
            _strs(r.get("via")),
            _strs(r.get("spec")),
            _strs(r.get("do")),
            str(r.get("signals", "''")),
        )
        for r in data.get("rules") or ()
    )
    props = tuple(
        Property(
            str(pname),
            str(b["kind"]),
            _conserved(b) if b["kind"] == "conservation" else str(b["expr"]),
            str(b.get("when", "True")),
            str(b.get("doc", "")),
            _strs(b.get("spec")),
        )
        for pname, b in dict(data.get("properties") or {}).items()
    )
    return Machine(
        name=name,
        doc=str(data.get("doc", "")).strip(),
        vars=tuple(variables),
        inputs=tuple(inputs),
        rules=rules,
        observe=_strs(data.get("observe")),
        derived=tuple((str(k), str(v)) for k, v in dict(data.get("derived") or {}).items()),
        params=_strs(data.get("params")),
        properties=props,
        check_bound=int(data.get("check_bound", 2)),
        external=tuple((str(who), _strs(names)) for who, names in dict(data.get("external") or {}).items()),
        links=tuple(
            (str(link["from"]), str(link["to"]))
            for link in data.get("links") or ()
            if link.get("role", "drive") in ("drive", "pool")
        ),
        pools=tuple(
            (str(link["from"]), str(link["to"])) for link in data.get("links") or () if link.get("role") == "pool"
        ),
        vetoes=tuple(
            (str(link["from"]), str(link["to"]), _strs(link.get("answers")))
            for link in data.get("links") or ()
            if link.get("role", "drive") == "veto"
        ),
        feedback=tuple(
            (str(link["from"]), str(link["to"])) for link in data.get("links") or () if link.get("feedback")
        ),
        carries=tuple(_carry(k, v) for k, v in dict(data.get("carries") or {}).items()),
        offers=tuple(_offer(k, v) for k, v in dict(data.get("offers") or {}).items()),
        brought_by=_strs(data.get("brought_by")),
        effects=tuple(
            (str(local), str(body["effect"]), _strs(body.get("answers")))
            for local, body in dict(data.get("effects") or {}).items()
        ),
        on_return=_told(data, "on_return"),
        on_raise=_told(data, "on_raise"),
        version=str(data.get("version", "")),
        sha256=canonical_sha256(data),
    )


def _told(data: Mapping[str, Any], key: str) -> tuple[tuple[str, str], ...]:
    """``(effect name, input)`` of each effect entry that says ``key`` (``on_return`` or ``on_raise``)."""
    return tuple(
        (str(body["effect"]), str(body[key])) for body in dict(data.get("effects") or {}).values() if body.get(key)
    )


def _conserved(body: Mapping[str, Any]) -> str:
    """The invariant a ``conservation`` property says: the parts add up to the total."""
    parts = _strs(body.get("parts"))
    if not parts or not body.get("total"):
        raise ValueError("a conservation property says its parts: [..] and its total")
    return f"{' + '.join(parts)} == {body['total']}"


def _carry(name: Any, body: Any) -> Carry:
    body = dict(body or {})
    kind = str(body.get("type", "nat"))
    return Carry(
        str(name),
        kind,
        int(body.get("max", 0)),
        _strs(body.get("values")),
        str(body.get("on_send", "")),
        str(body.get("from", "")),
        str(body.get("on_receive", "")),
        bool(body.get("required", False)),
        bool(body.get("unverified", False)),
    )


def _offer(name: Any, body: Any) -> tuple[str, str, tuple[str, ...]]:
    """An offered transition: ``name: "what it is"`` or ``name: {doc: ..., answers: [...]}`` (default: every answer)."""
    if isinstance(body, Mapping):
        return str(name), str(body.get("doc", "")), _strs(body.get("answers")) or ANSWERS
    return str(name), str(body), ANSWERS


def loads(text: str) -> Machine:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    data = safe_yaml_load(text)
    if not isinstance(data, dict):
        raise ValueError("a machine file is a YAML mapping")
    return from_dict(data)


def load_file(path: str | Path) -> Machine:
    """A machine from a ``machine.yaml`` (a plugin ships one), checked: a file that breaks a rule is refused, and so is
    one whose commands name an effect nobody registered or no executor serves (``checks.verify``, the same as a spec of
    this package)."""
    from mas.runtime.machines import checks, groups  # at first use: the checks read the effect registry

    path = Path(path)
    try:
        machine = loads(path.read_text(encoding="utf-8")).check()
    except (ValueError, KeyError, TypeError, SyntaxError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    groups.declare_outer(machine)
    return checks.verify(machine)


#: Called after every step taken by :meth:`Machine.run` with ``(machine, input, state before, state after, output,
#: accepted)``; ``None`` (the default) costs one global read per step. ``mas.runtime.machines.trace`` installs it.
_observer: Callable[[Any, str, tuple, tuple, Any, bool], None] | None = None


def set_observer(fn: Callable[[Any, str, tuple, tuple, Any, bool], None] | None) -> Callable | None:
    """Listen to every step of every machine (``None``: stop); returns the one that listened before."""
    global _observer
    old, _observer = _observer, fn
    return old


SPECS = Path(__file__).with_name("specs")
NAMES = tuple(sorted(p.stem for p in SPECS.glob("*.yaml")))  # every table of ``specs/``, by name
_loaded: dict[str, Machine] = {}


def load(name: str) -> Machine:
    """The machine of MAS Lab called ``name`` (one object, shared: the spec is immutable)."""
    if name not in _loaded:
        if name not in NAMES:
            raise KeyError(f"no machine {name!r}; there are {', '.join(NAMES)}")
        _loaded[name] = load_file(SPECS / f"{name}.yaml")
    return _loaded[name]


def shipped_files() -> list[tuple[str, Path]]:
    """The machine files the libraries ship, as ``(package, path)``: every ``*.machine.yaml`` (and ``machine.yaml``)
    under the package of a library of ``mas.runtime.manifest_libraries``, sorted by path. ``package`` is the dotted
    name of the folder that holds it."""
    import importlib
    import importlib.metadata

    found: list[tuple[str, Path]] = []
    for ep in sorted(importlib.metadata.entry_points(group="mas.runtime.manifest_libraries"), key=lambda e: e.name):
        try:
            root = Path(next(iter(importlib.import_module(ep.value).__path__)))
        except (ImportError, StopIteration, AttributeError):
            continue
        for path in sorted({*root.rglob("*.machine.yaml"), *root.rglob("machine.yaml")}):
            if "tests" in path.relative_to(root).parts:
                continue
            parts = path.parent.relative_to(root).parts
            found.append((".".join((ep.value, *parts)), path))
    return found


_shipped: dict[str, Machine] | None = None


def shipped() -> dict[str, Machine]:
    """The machines the libraries ship, by name. A plugin that asks for commands ships, in the folder of its machine
    files, a module ``machines`` that serves their groups (:func:`mas.runtime.machines.groups.serve_group`) and loads
    them; it is imported here before the files are read, so a file whose group nobody serves is a failure, not a
    skip. One object per name, shared."""
    import importlib
    import importlib.util

    global _shipped
    if _shipped is None:
        out: dict[str, Machine] = {}
        for package, path in shipped_files():
            module = f"{package}.machines"
            if importlib.util.find_spec(module) is not None:
                importlib.import_module(module)
            machine = load_file(path)
            if machine.name in out and out[machine.name].sha256 != machine.sha256:
                raise ValueError(f"{path}: the machine {machine.name!r} is shipped twice")
            out[machine.name] = machine
        _shipped = out
    return _shipped


def machine_named(name: str) -> Machine:
    """A machine of the runtime (``specs/``) or one a library ships, by name."""
    return load(name) if name in NAMES else shipped()[name]
