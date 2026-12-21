#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The properties of the machines of an agent, checked on the machines run together.

``check_properties`` walks one machine alone. Here the machines an agent brings are wired by the coupling
(``mas.runtime.machines.specs.couplings.host``) and walked as one: from the start, every input the outside may give (the
coupling's ``external``) is fed to every machine, and what a machine says is delivered along the links, as the host
does. A property written in the spec of a machine is then held to every state and every step the whole reaches, so a
machine that keeps its property alone but is driven by another into a state it never meets alone is found.

Machines with no link between them cannot reach one another's state or inputs, so each linked group is walked on its
own. A group of linked machines is not fed the inputs that stop the run (``STOPS_THE_RUN``: an abort, a human's
terminate, a session ended by governance), or "a turn can end" would hold by stopping the run; each machine is walked
with them alone. A group is walked up to ``CAP`` states; a property of a group that did not finish is
``not_checked``, never ``holds``.
"""

from __future__ import annotations

import dataclasses
import functools
from collections import deque
from collections.abc import Mapping
from typing import Any

from mas.runtime.machines import spec as machine_spec
from mas.runtime.machines.coupling import Coupling
from mas.runtime.machines.spec import Machine

CAP = 30_000  # states of one group a walk keeps before it gives up
# Three inputs stop the run (an abort, a human's terminate, which a paused machine keeps until it resumes, and a
# governance that ends the session). After a stop no turn is taken, and a turn that "can end" because the run can be
# stopped would make the property empty, so a group of linked machines is not fed them (each machine is walked alone
# with them, as ``check_properties`` does). A named limit.
STOPS_THE_RUN = frozenset({"abort", "hitl_terminate", "ctx_ended"})


@functools.cache
def _compiled(expr: str, names: tuple[str, ...]) -> Any:
    return machine_spec.compile_expr(expr, machine_spec.Scope({n: i for i, n in enumerate(names)}))


def _eval(expr: str, env: Mapping[str, Any]) -> Any:
    names = tuple(env)
    return _compiled(expr, names)(tuple(env[n] for n in names), ())


def groups(coupling: Coupling, names: list[str]) -> list[list[str]]:
    """The machines of ``names`` that are linked, directly or not, in groups; one that has no link is a group of one."""
    parent = {n: n for n in names}

    def find(n: str) -> str:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for (src, _), (dst, _) in coupling.links:
        if src in parent and dst in parent:
            parent[find(src)] = find(dst)
    out: dict[str, list[str]] = {}
    for n in names:
        out.setdefault(find(n), []).append(n)
    return list(out.values())


def _walk(coupling: Coupling, tables: Mapping[str, Machine], stops: bool) -> tuple[list, list, bool]:
    """``(states, steps, complete)``: every composed state reached, every step a machine took (machine, input, state
    before, state after, output, accepted, composed state before, composed state after), and whether the walk ended.
    With ``stops`` the inputs that stop the run are fed too; the environment rules of the coupling limit what is fed
    to a group of linked machines (a machine walked alone is fed whatever its own ``where`` allows)."""
    order = list(tables)
    wired = dataclasses.replace(
        coupling,
        links=tuple(link for link in coupling.links if link[0][0] in tables and link[1][0] in tables),
        routes={src: dst for src, dst in coupling.routes.items() if src[0] in tables and dst[0] in tables},
    )  # a route to a machine that is not here is no route: the input stays the machine's own
    net = wired.network(tables)
    start = tuple(net.states[n] for n in order)
    index = {start: 0}
    states = [start]
    steps: list[tuple] = []
    seen: list[tuple] = []

    def watch(machine: Any, inp: str, before: tuple, after: tuple, out: Any, accepted: bool) -> None:
        seen.append((machine.name, inp, before, after, str(out), accepted))

    previous = machine_spec.set_observer(watch)
    try:
        todo: deque[int] = deque([0])
        while todo:
            here = todo.popleft()
            for name in order:
                for inp in wired.external.get(name, {}):
                    if len(order) > 1 and inp in STOPS_THE_RUN and not stops:
                        continue
                    net.states = dict(zip(order, states[here], strict=True))
                    if len(order) > 1 and not wired.allows(name, inp, net.states, tables):
                        continue  # the host cannot be asked this in this state
                    if not tables[name].in_scope(net.states[name], inp):
                        continue  # past the bound of the walk: out of scope, not forbidden
                    seen.clear()
                    net.feed(name, inp)
                    now = tuple(net.states[n] for n in order)
                    if not all(v.holds(x) for n in order for v, x in zip(tables[n].vars, net.states[n], strict=True)):
                        continue  # a counter the walk caps
                    if now not in index:
                        if len(states) >= CAP:
                            return states, steps, False
                        index[now] = len(states)
                        states.append(now)
                        todo.append(index[now])
                    steps += [(*s, here, index[now]) for s in seen]
    finally:
        machine_spec.set_observer(previous)
    return states, steps, True


def _holds_everywhere(
    machines: list[Machine], position: int, prop: Any, states: list, steps: list, edges: list[tuple[int, int]]
) -> str | None:
    """``None`` when ``prop`` of ``machines[position]`` holds on the walk, else the witness."""
    machine = machines[position]
    if prop.kind in ("invariant", "conservation"):
        for st in states:
            if not _eval(prop.expr, machine.env(st[position])):
                return f"fails in {machine.env(st[position])}"
        return None
    if prop.kind == "transition":
        for name, inp, before, after, out, accepted, _, _ in steps:
            if name != machine.name or not accepted:
                continue
            env = {
                **machine.env(before),
                **{f"next_{k}": v for k, v in machine.env(after).items()},
                "input": inp,
                "out": out,
            }
            if _eval(prop.when, env) and not _eval(prop.expr, env):
                return f"fails on {inp} in {machine.env(before)} (says {out!r})"
        return None
    good = {i for i, st in enumerate(states) if _eval(prop.expr, machine.env(st[position]))}  # reaches
    back: dict[int, set[int]] = {}
    for src, dst in edges:
        back.setdefault(dst, set()).add(src)
    todo = list(good)
    while todo:
        for src in back.get(todo.pop(), ()):
            if src not in good:
                good.add(src)
                todo.append(src)
    lost = [i for i in range(len(states)) if i not in good]
    return f"fails from {machine.env(states[lost[0]][position])}" if lost else None


def composed(
    coupling: Coupling, tables: Mapping[str, Machine], stop_properties: frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    """One row per linked group of ``tables``: ``{"machines", "states", "complete", "properties"}`` where ``properties``
    maps ``machine.property`` to ``"holds"``, ``"fails: <witness>"`` or ``"not_checked: <why>"``.

    The properties in ``stop_properties`` (``machine.property``) are held on a second walk that is also fed the inputs
    that stop the run (``stops`` in the row: how many states it took); every other property is held on the walk that is
    not. A property is on exactly one of them."""
    out = []
    bounded = {n: (m.bounded() if any(v.domain is None for v in m.vars) else m) for n, m in tables.items()}
    for names in groups(coupling, list(tables)):
        part = {n: bounded[n] for n in names}
        row: dict[str, Any] = {"machines": names, "complete": True, "properties": {}}
        for stops in (False, True):
            wanted = [
                (position, name, prop)
                for position, name in enumerate(names)
                for prop in part[name].properties
                if (f"{name}.{prop.name}" in stop_properties) == stops
            ]
            if not wanted:
                continue
            states, steps, complete = _walk(coupling, part, stops)
            edges = [(s[-2], s[-1]) for s in steps]
            row["states" if not stops else "states_with_stops"] = len(states)
            row["complete"] = row["complete"] and complete
            for position, name, prop in wanted:
                key = f"{name}.{prop.name}"
                if not complete:
                    row["properties"][key] = f"not_checked: the walk of {', '.join(names)} passed {CAP} states"
                    continue
                witness = _holds_everywhere([part[n] for n in names], position, prop, states, steps, edges)
                row["properties"][key] = "holds" if witness is None else f"fails: {witness}"
        row.setdefault("states", 0)
        out.append(row)
    return out
