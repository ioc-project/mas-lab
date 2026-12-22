#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What `mas-ctl verify --mas` proves about a whole team: checks over every agent's tables and the wiring between them.

Optional and off by default (nothing here runs without ``--mas``). The checks are compositional: each one reads the
machine table of an agent once (a walk of that one table, never of a product of tables) and then reasons over the
delegation and ``carries:`` edges, so the work grows with the number of agents and edges.

* WM-1  ``delegated_budget_conserved``: what a table hands on with a message is exactly what it no longer holds, and
        what the receiving table takes is exactly what the message carried (the step of each side balances);
* WM-2  ``team_tokens_conserved``: with WM-1 and each table's own conservation, the team's total is the sum of what
        the host funded: no grant is lost when a table refuses it, no input other than a send or a receipt moves the
        hand-on or received accounts, and every number sent has a table that takes it;
* WM-3  ``cross_agent_order``: a table whose result depends on the order two carried messages arrive in is fed by one
        sender over a link that keeps order (or whose sender waits for each answer); otherwise it is a race;
* WM-4  ``no_team_deadlock``: no ring of agents each waiting on the next, from the delegation edges, and no ring of
        agents that each need a grant from the next before the tables let them send any.

A result is typed: ``proven`` (the analysis is complete), ``bounded`` (it is complete within the counter bound it
states: a ``nat`` is walked up to its ``check_bound``), ``unproven`` (the check could not conclude, for example an
agent the team names was not given) or ``violated`` (with the witness). ``unproven`` and ``violated`` both fail the
run: a check that cannot run is a failure, never a skip. What no check covers is listed in :data:`LIMITS`.
"""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import product
from typing import Any

from mas.runtime.machines.spec import Carry, Machine, Refusal, names_in, parse

PROVEN, BOUNDED, UNPROVEN, VIOLATED = "proven", "bounded", "unproven", "violated"
STATES = (PROVEN, BOUNDED, UNPROVEN, VIOLATED)
FAILING = (UNPROVEN, VIOLATED)

#: The properties of ``mas_properties.yaml`` each check closes, by invariant id.
PROPERTY = {
    "WM-1": "delegated_budget_conserved",
    "WM-2": "team_tokens_conserved",
    "WM-3": "cross_agent_order",
    "WM-4": "no_team_deadlock",
}

LIMITS = (
    "a `nat` of a table is walked up to its `check_bound`: a result that needed it says `bounded` and names the bound",
    "two tables count in the same unit when they carry the same name (`budget.slice`): the unit is not checked",
    "order is checked for the state that travels (`carries:`); the order of messages that carry none is the link's",
    "a wait is read from the delegation style and send API of the spec (`waits_on`), not from the model's choices",
    "a link whose plugin cannot be found, or declares no capabilities, is unknown and the order over it is unproven",
)


@dataclass(frozen=True)
class Team:
    """What the checks read: the tables of each agent, who waits for whom, and each enabled edge with its link."""

    tables: Mapping[str, list[Machine]]
    waits: Mapping[str, set[str]]
    edges: Mapping[tuple[str, str], Mapping[str, Any]]  # (sender, receiver) -> {"link": binding, "ordered": bool|None}
    given: frozenset[str]

    @property
    def agents(self) -> list[str]:
        return sorted(self.given)

    @property
    def unseen(self) -> frozenset[str]:
        """The peers an edge names and nobody gave: what they take and do cannot be seen."""
        return frozenset(b for _, b in self.edges if b not in self.given)


def team_of(
    tables: Mapping[str, list[Machine]],
    specs: Mapping[str, dict],
    links: Mapping[str, Any],
    waits: Mapping[str, set[str]],
) -> Team:
    """The team from what ``verify`` already read: ``tables`` (agent -> its machines), the specs (their peers are the
    edges), ``links`` (an agent's default link) and ``waits`` (``verify.waits_on`` of each spec)."""
    from mas.library.standard.lib.comm.capabilities import declared_capabilities
    from mas.testkit import transport

    edges: dict[tuple[str, str], Mapping[str, Any]] = {}
    for a, spec in specs.items():
        for b, edge in transport.edges_of(spec).items():
            if not edge["enabled"]:
                continue
            binding = edge["link"] or links.get(a) or "local"
            caps = declared_capabilities(binding)
            edges[(a, b)] = {"link": binding, "ordered": None if caps is None else bool(caps.get("ordered"))}
    return Team(dict(tables), {a: set(w) for a, w in waits.items()}, edges, frozenset(specs))


# ---------------------------------------------------------------------------------------------------------------------
# one table, walked once
# ---------------------------------------------------------------------------------------------------------------------


class _Table:
    """One machine, walked over its reachable states (a ``nat`` capped at ``check_bound``)."""

    def __init__(self, machine: Machine) -> None:
        self.machine = machine
        nat = any(v.domain is None for v in machine.vars)
        self.m = machine.bounded() if nat else machine
        self.bound: int | None = self.m.bound if nat else None
        self.graph = self.m.reachable()
        self.ledger = _ledger(machine)
        self.vars = [v for v in machine.names]

    def env(self, state: tuple) -> dict[str, Any]:
        return self.m.env(state)

    def moves(self, skip: Iterable[str] = ()) -> Iterable[tuple[tuple, str, Any]]:
        skip = set(skip)
        for s in self.graph.states:
            for inp in self.m.inputs:
                if inp.name not in skip and self.m.in_scope(s, inp.name):
                    yield s, inp.name, self.m.step(s, inp.name)

    def fits(self, state: tuple) -> bool:
        return all(v.holds(x) for v, x in zip(self.m.vars, state, strict=True))

    def deliver(self, state: tuple, carry: Carry, given: int, inp: str | None = None) -> tuple[tuple, bool] | None:
        """The state after the input a carried field is taken by, with ``given`` as its parameter; ``None`` when the
        step leaves the walk's bound (not a refusal of the table: the cap is the walk's)."""
        params = self.m.params_for(**{**{p: self.bound for p in self.m.params}, carry.name: given})
        try:
            nxt, _out, ok = self.m.run(state, inp or carry.on_receive, params)
        except Refusal:
            return None
        return (nxt, ok) if self.fits(nxt) else None

    def values(self, carry: Carry) -> range:
        if carry.type == "symbol":
            return range(len(carry.values))
        return range(1, min(carry.max, self.bound if self.bound is not None else 3) + 1)

    def bounds(self) -> dict[str, int]:
        return {self.machine.name: self.bound} if self.bound is not None else {}


def _ledger(machine: Machine) -> tuple[str, str] | None:
    """``(left, right)`` of the conservation property of a table (``held + handed + spent == funded + received``)."""
    for prop in machine.properties:
        if prop.kind == "conservation":
            tree = parse(prop.expr)
            if isinstance(tree, ast.Compare) and len(tree.ops) == 1 and isinstance(tree.ops[0], ast.Eq):
                return ast.unparse(tree.left), ast.unparse(tree.comparators[0])
    return None


def _delta(t: _Table, before: tuple, after: tuple, names: Iterable[str]) -> dict[str, int]:
    b, a = t.env(before), t.env(after)
    return {n: a[n] - b[n] for n in names}


def _total_delta(t: _Table, before: tuple, after: tuple, expr: str) -> int:
    from mas.runtime.machines.spec import evaluate

    return evaluate(expr, t.env(after)) - evaluate(expr, t.env(before))


class _Tables:
    """The tables of a team, each walked once; a table that cannot be walked is remembered with the reason."""

    def __init__(self, team: Team) -> None:
        self.team = team
        self._seen: dict[str, _Table | str] = {}
        self._cache: dict[tuple, Any] = {}
        self.unwalkable: list[str] = []
        self.touched: dict[str, int] = {}  # the counter bounds of the tables the running check read

    def get(self, agent: str, machine: Machine) -> _Table | None:
        """The walk of a table, made once however many agents run the same one (the same file: the same digest)."""
        key = machine.sha256 or str(id(machine))
        if key not in self._seen:
            try:
                self._seen[key] = _Table(machine)
            except ValueError as exc:
                self._seen[key] = str(exc)
                self.unwalkable.append(f"{agent}: {machine.name} cannot be walked: {exc}")
        got = self._seen[key]
        if isinstance(got, _Table):
            self.touched.update(got.bounds())
            return got
        return None

    def begin(self) -> None:
        self.touched = {}

    def carrying(self, kind: str | None = None) -> Iterable[tuple[str, Machine, Carry]]:
        for a in self.team.agents:
            for m in self.team.tables.get(a, ()):
                for c in m.carries:
                    if kind is None or c.type == kind:
                        yield a, m, c

    def balance(self, agent: str, machine: Machine, carry: Carry) -> tuple[list[str], set[str], set[str]]:
        """``(problems, handed accounts, received accounts)`` of one carried number in one table, walked once."""
        key = (agent, machine.sha256 or str(id(machine)), carry.name)
        t = self.get(agent, machine)  # also notes the bound of the table for the running check
        if key not in self._cache:
            self._cache[key] = ([], set(), set()) if t is None else _balance(agent, t, carry)
        return self._cache[key]


def _verdict(
    inv_id: str,
    problems: list[str],
    unproven: list[str],
    tables: _Tables,
    ok: str,
    *,
    bounded: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    """``violated`` first (a witness is the most useful thing), then ``unproven``, else ``bounded`` when a counter was
    capped for what was read, else ``proven``."""
    bounds = dict(tables.touched) if bounded else {}
    unproven = [*unproven, *tables.unwalkable]
    if problems:
        state, why = (
            VIOLATED,
            "; ".join(problems[:3]) + (f" (and {len(problems) - 3} more)" if len(problems) > 3 else ""),
        )
    elif unproven:
        state, why = UNPROVEN, "; ".join(unproven[:3])
    else:
        state, why = (BOUNDED if bounds else PROVEN), ok
    return {"id": inv_id, "property": PROPERTY[inv_id], "state": state, "why": why, "bounds": bounds, **extra}


# ---------------------------------------------------------------------------------------------------------------------
# WM-1: what is handed on is what is no longer held, and what is taken is what was carried
# ---------------------------------------------------------------------------------------------------------------------


def _balance(who: str, t: _Table, c: Carry) -> tuple[list[str], set[str], set[str]]:
    """``(problems, handed, received)`` of one carried number in one table.

    On every accepted send the carried number leaves one part of the ledger (it is no longer held) and enters another
    (it was handed on), and the total is unchanged: ``handed`` is the parts that took it in every send. On every receipt
    the total grows by exactly the carried number, in one variable of the total: ``received`` is those variables."""
    where = f"{who}: {t.machine.name}.{c.name}"
    if t.ledger is None:
        return (
            [f"{where}: the table states no conservation property, so what it carries is not accounted"],
            set(),
            set(),
        )
    left, right = t.ledger
    parts = [n for n in names_in(left) if n in t.vars]
    inflow = [n for n in names_in(right) if n in t.vars]
    handed: set[str] | None = None
    received: set[str] | None = None
    if c.on_send:
        for s, _inp, mv in (m for m in t.moves() if m[1] == c.on_send):
            v = t.env(mv.state)[c.source or c.name] if mv.accepted else 0
            if not v:
                continue
            d = _delta(t, s, mv.state, parts)
            held = {n for n in parts if d[n] == -v}
            gave = {n for n in parts if d[n] == v}
            if not held or not gave:
                return [f"{where}: it carries {v} and its parts do not move by {v} in {t.env(s)}"], set(), set()
            if any(d[n] != 0 for n in parts if n not in held | gave) or _total_delta(t, s, mv.state, right):
                return [f"{where}: a send changes more than the hand-on in {t.env(s)}"], set(), set()
            handed = gave if handed is None else handed & gave
            if not handed:
                return [f"{where}: no one part is what it handed on in every send ({t.env(s)})"], set(), set()
    if c.on_receive:
        for s, v in product(t.graph.states, t.values(c)):
            got = t.deliver(s, c, v)
            if got is None or not got[1]:
                continue
            d = _delta(t, s, got[0], inflow)
            if _total_delta(t, s, got[0], right) != v or _total_delta(t, s, got[0], left) != v:
                return [f"{where}: taking {v} changes what it counts by another amount in {t.env(s)}"], set(), set()
            here = {n for n in inflow if d[n] == v}
            received = here if received is None else received & here
            if not received:
                return [f"{where}: no one variable of its total grows by what it takes ({t.env(s)})"], set(), set()
    return [], handed or set(), received or set()


def delegated_budget_conserved(team: Team, tables: _Tables | None = None) -> dict[str, Any]:
    """WM-1, over every table that carries a number: the send and the receipt each balance."""
    tables = tables or _Tables(team)
    tables.begin()
    problems: list[str] = []
    unproven = [f"the agent {b} was not given" for b in sorted(team.unseen)]
    seen = 0
    for a, m, c in tables.carrying("nat"):
        seen += 1
        problems += tables.balance(a, m, c)[0]
    return _verdict(
        "WM-1",
        problems,
        unproven,
        tables,
        f"{seen} carried number(s): each send hands on what the table no longer holds and each receipt adds what "
        "the message carried"
        if seen
        else "no table carries a number: nothing is handed on between agents",
        carried=seen,
    )


# ---------------------------------------------------------------------------------------------------------------------
# WM-2: the team's total is what the host funded
# ---------------------------------------------------------------------------------------------------------------------


def _conserves(who: str, t: _Table) -> list[str]:
    from mas.runtime.machines.spec import check_properties

    if t.ledger is None:
        return [f"{who}: {t.machine.name} states no conservation property"]
    return [f"{who}: {why}" for why in check_properties(t.machine)]


def _closed_books(who: str, t: _Table, c: Carry, accounts: set[str]) -> tuple[list[str], set[str]]:
    """What the other inputs of the table do to the books of one carried number: ``(problems, funding inputs)``. A
    receipt is never refused (the sender gave the grant up, so a refusal loses it in flight), only a send or a receipt
    moves the hand-on and received accounts, and nothing destroys what the table counts; an input that adds to it is
    the host's funding."""
    problems: list[str] = []
    funding: set[str] = set()
    for s, v in product(t.graph.states, t.values(c) if c.on_receive else ()):
        got = t.deliver(s, c, v)
        if got is not None and not got[1]:
            problems.append(f"{who}: {t.machine.name} refuses a grant of {v} in {t.env(s)}: it is lost in flight")
            break
    if t.ledger is None:
        return problems, funding
    right = t.ledger[1]
    carried = {x.on_send for x in t.machine.carries} | {x.on_receive for x in t.machine.carries}
    for s, inp, mv in t.moves(skip=carried - {""}):
        if not mv.accepted:
            continue
        moved = sorted(n for n in accounts if _delta(t, s, mv.state, [n])[n])
        gain = _total_delta(t, s, mv.state, right)
        if moved:
            problems.append(
                f"{who}: {t.machine.name}.{inp} moves {', '.join(moved)}, which only a send or a receipt may"
            )
            break
        if gain < 0:
            problems.append(f"{who}: {t.machine.name}.{inp} destroys {-gain} of what the table counts")
            break
        if gain > 0:
            funding.add(f"{who}.{t.machine.name}.{inp}")
    return problems, funding


def team_tokens_conserved(team: Team, tables: _Tables | None = None) -> dict[str, Any]:
    """WM-2: the team's total (what is held, handed on and spent, with what is in flight) is what the host funded."""
    tables = tables or _Tables(team)
    tables.begin()
    problems: list[str] = []
    unproven = [f"the agent {b} was not given" for b in sorted(team.unseen)]
    funding: set[str] = set()
    walked: set[tuple[str, str]] = set()
    for a, m, c in tables.carrying("nat"):
        t = tables.get(a, m)
        if t is None:
            continue
        if (a, m.name) not in walked:
            walked.add((a, m.name))
            problems += _conserves(a, t)
        _bad, handed, received = tables.balance(a, m, c)
        more, funds = _closed_books(a, t, c, handed | received)
        problems += more
        funding |= funds
    # every number sent has a table at the other end that takes it, or it leaves the team
    for a, b in sorted(team.edges):
        if b not in team.given:
            continue
        takes = {(m.name, c.name) for m in team.tables.get(b, ()) for c in m.carries if c.on_receive}
        problems += [
            f"{a} -> {b}: {m.name}.{c.name} is sent and no table of {b} takes it: it leaves the team"
            for m in team.tables.get(a, ())
            for c in m.carries
            if c.type == "nat" and c.on_send and (m.name, c.name) not in takes
        ]
    sources = f"the host funds it through {', '.join(sorted(funding))}" if funding else "no input funds it"
    return _verdict(
        "WM-2",
        problems,
        unproven,
        tables,
        f"{len(walked)} table(s) conserve what they hold, every number sent is taken and no grant is refused; "
        f"{sources}: the team's total, with what is in flight, is what was funded"
        if walked
        else "no table carries a number: there is no team total to conserve",
        funding=sorted(funding),
    )


# ---------------------------------------------------------------------------------------------------------------------
# WM-3: carried messages that do not commute need an order
# ---------------------------------------------------------------------------------------------------------------------


def _order_witness(t: _Table) -> str | None:
    """The first pair of carried receipts the table answers differently in the two orders, or ``None``."""
    takes = [(c, v) for c in t.machine.carries if c.on_receive for v in t.values(c)]
    for s in t.graph.states:
        for (c1, v1), (c2, v2) in product(takes, takes):
            if (c1.name, v1) >= (c2.name, v2):
                continue
            ab = _two(t, s, (c1, v1), (c2, v2))
            ba = _two(t, s, (c2, v2), (c1, v1))
            if ab is not None and ba is not None and ab != ba:
                return f"{c1.name}={v1} then {c2.name}={v2} differs from the other order in {t.env(s)}"
    return None


def _two(t: _Table, s: tuple, first: tuple[Carry, int], second: tuple[Carry, int]) -> tuple | None:
    one = t.deliver(s, first[0], first[1])
    if one is None:
        return None
    two = t.deliver(one[0], second[0], second[1])
    return None if two is None else (two[0], one[1] and two[1])


def cross_agent_order(team: Team, tables: _Tables | None = None) -> dict[str, Any]:
    """WM-3: a table that is sensitive to the order of carried receipts has one sender, over an ordered link or a
    sender that waits for each answer."""
    tables = tables or _Tables(team)
    tables.begin()
    problems: list[str] = []
    unproven: list[str] = [f"the agent {b} was not given" for b in sorted(team.unseen)]
    sensitive = 0
    fed = 0
    checked = 0
    for b in team.agents:
        for m in team.tables.get(b, ()):
            if not any(c.on_receive for c in m.carries):
                continue
            checked += 1
            t = tables.get(b, m)
            if t is None:
                continue
            witness = _order_witness(t)
            if witness is None:
                continue
            sensitive += 1
            senders = sorted(
                a
                for (a, to) in team.edges
                if to == b
                and any(
                    (m.name, c.name) == (x.name, c.name) for x in team.tables.get(a, ()) for c in x.carries if c.on_send
                )
            )
            fed += bool(senders)
            if len(senders) > 1:
                problems.append(
                    f"{b}: {m.name} is order-sensitive ({witness}) and {', '.join(senders)} send to it: they race"
                )
            for a in senders:
                edge = team.edges[(a, b)]
                if b in team.waits.get(a, ()) or edge["ordered"]:
                    continue
                if edge["ordered"] is None:
                    unproven.append(f"{a} -> {b}: the link is unknown, so its order is unknown ({m.name}: {witness})")
                else:
                    problems.append(
                        f"{a} -> {b}: {m.name} is order-sensitive ({witness}) and the link does not claim `ordered` "
                        f"while {a} does not wait for each answer"
                    )
    return _verdict(
        "WM-3",
        problems,
        unproven,
        tables,
        f"{checked} receiving table(s): {sensitive} depend on the order of what they receive ({fed} fed: each by one "
        "sender over an ordered link or a sender that waits); the others take their receipts in any order"
        if checked
        else "no table takes carried state: no message order matters",
        sensitive=sensitive,
    )


# ---------------------------------------------------------------------------------------------------------------------
# WM-4: no ring of waiting agents
# ---------------------------------------------------------------------------------------------------------------------


def _ring(graph: Mapping[str, set[str]]) -> list[str] | None:
    """One cycle of ``graph`` (a depth-first search with colours: linear in nodes and edges), or ``None``."""
    colour: dict[str, int] = {}
    for root in sorted(graph):
        if colour.get(root):
            continue
        stack = [(root, iter(sorted(graph.get(root, ()))))]
        path = [root]
        colour[root] = 1
        while stack:
            node, it = stack[-1]
            for nxt in it:
                if colour.get(nxt) == 1:
                    return [*path[path.index(nxt) :], nxt]
                if not colour.get(nxt) and nxt in graph:
                    colour[nxt] = 1
                    path.append(nxt)
                    stack.append((nxt, iter(sorted(graph.get(nxt, ())))))
                    break
            else:
                colour[node] = 2
                path.pop()
                stack.pop()
    return None


def _can_send_alone(t: _Table, c: Carry, *, with_receipts: bool) -> bool:
    """Whether a send of ``c`` is accepted in a state the table reaches without taking any carried receipt (or, with
    ``with_receipts``, after any of them)."""
    receipts = {x.on_receive for x in t.machine.carries if x.on_receive}
    out: dict[int, list[int]] = {}
    for src, inp, dst, _o, ok in t.graph.edges:
        if ok and (with_receipts or inp not in receipts):
            out.setdefault(src, []).append(dst)
    seen, todo = {0}, deque([0])
    while todo:
        for nxt in out.get(todo.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    states = t.graph.states
    return any(t.m.in_scope(states[i], c.on_send) and t.m.step(states[i], c.on_send).accepted for i in seen)


def no_team_deadlock(team: Team, tables: _Tables | None = None) -> dict[str, Any]:
    """WM-4: no ring of agents that wait on each other for an answer, and none that each need a grant from the next
    before their tables let them send."""
    tables = tables or _Tables(team)
    tables.begin()
    problems: list[str] = []
    unproven = [f"the agent {b} was not given: a ring through it cannot be seen" for b in sorted(team.unseen)]
    graph = {a: {b for b in team.waits.get(a, ()) if b in team.given} for a in team.given}
    ring = _ring(graph)
    if ring:
        problems.append("agents wait for each other: " + " -> ".join(ring))
    # a ring of grants: an agent whose table sends only after a receipt waits on the agents that send to it
    alone: set[str] = set()
    needs: set[str] = set()
    for a, m, c in tables.carrying("nat"):
        t = tables.get(a, m)
        if t is None or not c.on_send:
            continue
        if _can_send_alone(t, c, with_receipts=False):
            alone.add(a)
        elif _can_send_alone(t, c, with_receipts=True):
            needs.add(a)
    senders = {a for (a, _b) in team.edges}
    live = set(alone)
    grows = True
    while grows:
        grows = False
        for a, b in team.edges:
            if a in live and b in needs and b not in live:
                live.add(b)
                grows = True
    starved = (needs & senders) - live
    waiting = {a: {x for (x, to) in team.edges if to == a and x in starved} for a in starved}  # a waits for its senders
    grants = _ring(waiting)
    if grants:
        problems.append("agents each need a grant from the next before they can send: " + " -> ".join(grants))
    return _verdict(
        "WM-4",
        problems,
        unproven,
        tables,
        f"{len(team.given)} agent(s), {sum(len(v) for v in graph.values())} wait edge(s): no ring of waiting agents "
        f"and no ring of grants ({len(alone)} agent(s) can send on their own funding)",
        bounded=bool(alone or needs),
    )


CHECKS = {
    "WM-1": delegated_budget_conserved,
    "WM-2": team_tokens_conserved,
    "WM-3": cross_agent_order,
    "WM-4": no_team_deadlock,
}


def report(team: Team) -> dict[str, Any]:
    """Every check on ``team``: ``{agents, edges, rows, limits, ok}``; ``ok`` is false for a row that is ``violated`` or
    ``unproven``. The tables are walked once and shared by the four checks."""
    tables = _Tables(team)
    rows = [check(team, tables) for check in CHECKS.values()]
    return {
        "agents": len(team.given),
        "edges": len(team.edges),
        "rows": rows,
        "limits": list(LIMITS),
        "ok": all(r["state"] not in FAILING for r in rows),
    }


def problems_of(whole: Mapping[str, Any]) -> list[str]:
    out = [f"{r['id']} {r['property']} {r['state']}: {r['why']}" for r in whole["rows"] if r["state"] in FAILING]
    return out + [f"the kit: {r['id']} {r['why']}" for r in whole.get("kit", ()) if r["state"] == "fail"]


def render_lines(whole: Mapping[str, Any], *, verbose: bool) -> list[str]:
    """One line per check with its typed result and, always, the bound it holds within; the limits when ``verbose``."""
    lines = [f"whole MAS ({whole['agents']} agent(s), {whole['edges']} edge(s))"]
    for r in whole["rows"]:
        within = f" within {r['bounds']}" if r["state"] == BOUNDED and r["bounds"] else ""
        lines.append(f"  {r['id']} {r['state']:9} {r['property']}{within}: {r['why']}")
    kit = whole.get("kit") or []
    if kit:
        lines.append("whole MAS kit: " + "  ".join(f"{r['id']} {r['state']}" for r in kit))
        lines += [f"    {r['id']} FAILED: {r['why']}" for r in kit if r["state"] == "fail"]
    if verbose:
        lines.append("whole MAS limits")
        lines += [f"  - {why}" for why in whole["limits"]]
    return lines


def kit_rows(*, run: bool) -> list[dict[str, str]]:
    """The kit that checks the checks (WM-1 to WM-5, each on a reference team and a mutant of it): ``not_checked``
    unless ``run``, else ``ok`` or ``fail`` with the reason."""
    from mas.testkit.contracts import whole_mas as kit

    if not run:
        return [
            {"id": i, "state": "not_checked", "why": "run with --run to check the check on a team that breaks it"}
            for i in kit.INVARIANTS
        ]
    return [
        {"id": i, "state": "ok" if verdict == "ok" else "fail", "why": detail or statement}
        for i, statement, verdict, detail in kit.run_invariants()
    ]
