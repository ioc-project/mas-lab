#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Write a machine as JSON or a graph, and compare a state graph with the machine's.

A graph an outside tool dumps is read back as JSON by :func:`compare` and checked to be exactly the table's graph, so
that tool's model, the table and the code are tied to each other without this kit knowing the tool.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from mas.testkit.machines.model import Machine


def graph_json(machine: Machine, depth: int | None = None, *, driven_only: bool = False) -> dict[str, Any]:
    """The reachable graph as JSON: ``states`` (one object per state), ``edges`` by index with input and output."""
    g = machine.reachable(depth, driven_only=driven_only)
    return {
        "machine": machine.name,
        "initial": 0,
        "states": [dict(zip(machine.names, s, strict=True)) for s in g.states],
        "edges": [{"from": a, "to": b, "input": i, "output": o, "accepted": ok} for a, i, b, o, ok in g.edges],
    }


def to_json(machine: Machine, depth: int | None = None) -> dict[str, Any]:
    return {
        "machine": machine.name,
        "doc": machine.doc,
        "vars": [
            {"name": v.name, "domain": "nat" if v.domain is None else list(v.domain), "init": v.init}
            for v in machine.vars
        ],
        "derived": dict(machine.derived),
        "observe": list(machine.observe),
        "inputs": [
            {"name": i.name, "event": i.event, "where": i.where, "driven": i.driven, "doc": i.doc, "spec": list(i.spec)}
            for i in machine.inputs
        ],
        "rules": [
            {
                "input": r.input,
                "guard": r.guard,
                "set": dict(r.set),
                "out": r.out,
                "accepted": r.accepted,
                "via": list(r.via),
                "spec": list(machine.cites(r)),
            }
            for r in machine.rules
        ],
        "graph": graph_json(machine, depth),
    }


def to_dot(machine: Machine, depth: int | None = None) -> str:
    g = machine.reachable(depth)
    label = lambda s: "\\n".join(f"{n}={x}" for n, x in zip(machine.names, s, strict=True))  # noqa: E731
    lines = [f"digraph {machine.name} {{", "  rankdir=LR;", '  node [shape=box, fontname="monospace"];']
    lines += [f'  s{i} [label="{label(s)}"{", peripheries=2" if i == 0 else ""}];' for i, s in enumerate(g.states)]
    for a, inp, b, out, ok in g.edges:
        style = "" if ok else ", style=dashed"
        lines.append(f'  s{a} -> s{b} [label="{inp} / {out}"{style}];')
    return "\n".join([*lines, "}", ""])


# ---- comparing a graph with the table's ---------------------------------------------------------------------------


def _key(machine: Machine, state: Any, names: tuple[str, ...]) -> tuple:
    if not isinstance(state, dict):
        raise ValueError(f"a state must be an object of variable values, got {state!r}")
    missing = [n for n in names if n not in state]
    if missing:
        raise ValueError(f"state {state!r} has no value for {missing}")
    return tuple(state[n] for n in names)


def normalize(machine: Machine, graph: dict[str, Any], names: tuple[str, ...]) -> tuple[list[tuple], dict, list[tuple]]:
    """``(states, dist, edges)`` of a graph given as JSON, over the variables ``names``. States are tuples. Edges are
    ``(from, to, input or None, output or None)``; ``from`` and ``to`` are indexes into ``states`` or state objects."""
    states = [_key(machine, s, names) for s in graph.get("states") or []]

    def at(ref: Any) -> tuple:
        return states[ref] if isinstance(ref, int) and not isinstance(ref, bool) else _key(machine, ref, names)

    edges = [(at(e["from"]), at(e["to"]), e.get("input"), e.get("output")) for e in graph.get("edges") or []]
    first = graph.get("initial", 0)
    start = at(first) if states or not isinstance(first, int) else None
    if start is None:
        raise ValueError("the graph has no states")
    return states, {"start": start}, edges


def _reach(start: tuple, edges: list[tuple], depth: int | None) -> tuple[dict[tuple, int], list[tuple]]:
    dist = {start: 0}
    todo = deque([start])
    out: dict[tuple, list[tuple]] = {}
    for e in edges:
        out.setdefault(e[0], []).append(e)
    kept: list[tuple] = []
    while todo:
        at = todo.popleft()
        if depth is not None and dist[at] >= depth:
            continue
        for e in out.get(at, []):
            kept.append(e)
            if e[1] not in dist:
                dist[e[1]] = dist[at] + 1
                todo.append(e[1])
    return dist, kept


def compare(
    machine: Machine,
    graph: dict[str, Any],
    depth: int | None = None,
    *,
    names: tuple[str, ...] | None = None,
    driven_only: bool = False,
    ignore_loops: bool = False,
) -> list[str]:
    """How ``graph`` differs from the table's reachable graph up to ``depth`` (all of it when ``None``); empty when it
    is exactly that graph. Both are cut at ``depth`` from their initial state, then states and edges are compared.
    The edges are compared with their input and output where the graph gives them, as plain moves where it does not."""
    names = names or machine.names
    index = [machine.names.index(n) for n in names]
    project = lambda s: tuple(s[i] for i in index)  # noqa: E731
    g = machine.reachable(depth, driven_only=driven_only)
    mine_edges = [
        (project(g.states[a]), project(g.states[b]), i, o)
        for a, i, b, o, _ok in g.edges
        if not (ignore_loops and a == b)
    ]
    try:
        _, info, theirs_raw = normalize(machine, graph, names)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return [f"the graph cannot be read: {exc}"]
    theirs_dist, theirs_edges = _reach(info["start"], theirs_raw, depth)
    if ignore_loops:
        theirs_edges = [e for e in theirs_edges if e[0] != e[1]]
    mine_dist, _ = _reach(project(machine.initial()), mine_edges, None)
    diffs: list[str] = []
    if info["start"] != project(machine.initial()):
        diffs.append(
            f"initial state is {dict(zip(names, info['start'], strict=True))}, the table's is "
            f"{dict(zip(names, project(machine.initial()), strict=True))}"
        )
    mine_states = {project(s) for s in g.states}
    show = lambda s: dict(zip(names, s, strict=True))  # noqa: E731
    diffs += [f"state only in the table: {show(s)}" for s in sorted(mine_states - set(theirs_dist), key=repr)]
    diffs += [f"state only in the graph: {show(s)}" for s in sorted(set(theirs_dist) - mine_states, key=repr)]
    labelled = bool(theirs_edges) and all(e[2] is not None for e in theirs_edges)
    with_out = labelled and all(e[3] is not None for e in theirs_edges)

    def flat(e: tuple) -> tuple:
        return (e[0], e[1], e[2], e[3]) if with_out else (e[0], e[1], e[2]) if labelled else (e[0], e[1])

    mine_set, their_set = {flat(e) for e in mine_edges}, {flat(e) for e in theirs_edges}

    def edge(e: tuple) -> str:
        extra = f" [{e[2]}" + (f" / {e[3]}" if with_out else "") + "]" if labelled else ""
        return f"{show(e[0])} -> {show(e[1])}{extra}"

    diffs += [f"edge only in the table: {edge(e)}" for e in sorted(mine_set - their_set, key=repr)]
    diffs += [f"edge only in the graph: {edge(e)}" for e in sorted(their_set - mine_set, key=repr)]
    del mine_dist
    return diffs
