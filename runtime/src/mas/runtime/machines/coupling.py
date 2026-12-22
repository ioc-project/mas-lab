#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""How machines plug into each other: a coupling is a spec too (schema ``coupling/v1``).

A machine says nothing about who feeds it. A coupling does: a *link* wires an output of one machine to an input of
another (``timer_inbox`` says ``message``; ``host_flow`` takes it as ``msg``), and an *external* declaration says who
else feeds an input (a human, the lifecycle, the clock, the model).

The load-time checks (:meth:`Coupling.problems`) fail when a link names an output or an input the machines do not
have, when an input is neither linked nor declared external (a dangling input), when an input is both, or when a
machine of the coupling breaks a rule of its own (exactly one rule for every input in every state).

:class:`Network` runs the machines together: it holds one state tuple for each, feeds one of them an input, and
delivers what that machine says to the inputs it is linked to, in the order the links are written, until nothing more
is said. A flavour or a MAS composes machines by name: a coupling lists the machines, a plugin brings its own
``machine.yaml``.

This module imports nothing of the testkit.
"""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from mas.runtime.machines.spec import SPECS, Machine, State, evaluate, load, load_file, names_in

COUPLINGS = SPECS / "couplings"
HOP_LIMIT = 1000  # a loop of links that never ends is an error, not a hang

Port = tuple[str, str]  # (machine, output or input)


def outputs(machine: Machine) -> set[str]:
    """Every output name a machine can say (the parts of ``a+b`` apart), and every signal of its rules."""
    out: set[str] = set()
    for rule in machine.rules:
        for text in (rule.out, rule.signals):
            for node in ast.walk(ast.parse(text.strip(), mode="eval")):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    out.update(w for w in node.value.split("+") if w)
    return out


@dataclass(frozen=True)
class Coupling:
    """The wiring of a set of machines."""

    name: str
    machines: tuple[str, ...]
    links: tuple[tuple[Port, Port], ...]  # (from machine.output, to machine.input), in delivery order
    external: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # machine -> {input: who feeds it}
    of_kind: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # plugin kind -> machines it brings
    doc: str = ""
    # An input of a machine that is one plugin API met in another situation: ``machine.input`` -> the API input.
    variant_of: Mapping[str, str] = field(default_factory=dict)
    # An API of a machine's group that the machine has no input for, with why (it changes nothing).
    no_input: Mapping[str, str] = field(default_factory=dict)
    vetoes: tuple[tuple[Port, Port], ...] = ()  # (from machine.offer, to machine.input): an offered transition's veto
    feedback: frozenset[tuple[Port, Port]] = frozenset()  # the links and vetoes that close a loop (left out of needs)
    pools: frozenset[tuple[Port, Port]] = frozenset()  # the links that draw on a counter their owner conserves
    # An outside source that feeds an input of one machine is, in this coupling, feeding an input of another: the
    # operator's steer on an idle agent is a message to the host (``dp_scheduler.steer`` -> ``host_flow.msg``), whose
    # slot begins the turn and tells the scheduler; the machine at the end says what follows and the links deliver it.
    routes: Mapping[Port, Port] = field(default_factory=dict)
    # What the outside may do, by input: ``machine.input`` -> an expression over the state of every machine, each
    # variable written ``<machine>_<variable>`` (``dp_scheduler_hold != 'none'``). An input with a rule is fed only in
    # the states where it holds; one without is fed whenever the machine's own ``where`` allows it.
    environment: Mapping[str, str] = field(default_factory=dict)
    base: Path | None = None  # where the coupling file is: a machine named ``x.yaml`` is read from there
    # Machines a plugin brings (not in the library of MAS Lab): by name, already read and checked.
    extra: Mapping[str, Machine] = field(default_factory=dict, compare=False)

    def tables(self) -> dict[str, Machine]:
        """The machines it names: one of MAS Lab by name, or a file beside the coupling (a plugin's machine)."""
        out: dict[str, Machine] = {}
        for name in self.machines:
            if name in self.extra:
                out[name] = self.extra[name]
            elif name.endswith(".yaml"):
                machine = load_file((self.base or Path()) / name)
                out[machine.name] = machine
            else:
                out[name] = load(name)
        return out

    def problems(self, tables: Mapping[str, Machine] | None = None) -> list[str]:
        """What is wrong with the declared ports against the machines (default: the ones the coupling names)."""
        tables = dict(tables) if tables is not None else self.tables()
        bad: list[str] = []
        for (src, out), (dst, inp) in (*self.links, *self.vetoes):
            bad += [
                f"link {src}.{out} -> {dst}.{inp}: {m} is not in the coupling" for m in (src, dst) if m not in tables
            ]
        for (src, out), (dst, inp) in self.links:
            if src in tables and out not in outputs(tables[src]):
                bad.append(f"link {src}.{out} -> {dst}.{inp}: {src} never says {out!r}")
            if dst in tables and inp not in {i.name for i in tables[dst].inputs}:
                bad.append(f"link {src}.{out} -> {dst}.{inp}: {dst} has no input {inp!r}")
        linked = {(dst, inp) for _, (dst, inp) in (*self.links, *self.vetoes)}
        for (src, offer), (dst, inp) in self.vetoes:
            if src in tables and offer not in {n for n, _, _ in tables[src].offers}:
                bad.append(f"veto {src}.{offer} -> {dst}.{inp}: {src} offers no transition {offer!r}")
            if dst in tables and inp not in {i.name for i in tables[dst].inputs}:
                bad.append(f"veto {src}.{offer} -> {dst}.{inp}: {dst} has no input {inp!r}")
            if src in tables and dst in tables:
                taken = {a for n, _, answers in tables[src].offers if n == offer for a in answers}
                given = {a for s, d, answers in tables[dst].vetoes if s == f"{src}.{offer}" for a in answers}
                if given - taken:
                    bad.append(
                        f"veto {src}.{offer} -> {dst}.{inp}: {dst} may answer {sorted(given - taken)}, "
                        f"which {src} does not take for {offer!r}"
                    )
        for (src, inp), (dst, to) in self.routes.items():
            if src not in tables or dst not in tables:
                bad.append(f"route {src}.{inp} -> {dst}.{to}: both machines must be in the coupling")
                continue
            if inp not in self.external.get(src, {}):
                bad.append(f"route {src}.{inp} -> {dst}.{to}: {src}.{inp} is not an external input")
            if to not in {i.name for i in tables[dst].inputs}:
                bad.append(f"route {src}.{inp} -> {dst}.{to}: {dst} has no input {to!r}")
        for (src, out), (dst, inp) in self.pools:
            if src in tables and not any(p.kind == "conservation" for p in tables[src].properties):
                bad.append(f"pool {src}.{out} -> {dst}.{inp}: {src} states no conservation property for its counter")
        for name, table in tables.items():
            ext = self.external.get(name, {})
            for i in table.inputs:
                if (name, i.name) not in linked and i.name not in ext:
                    bad.append(f"{name}.{i.name}: no machine drives it and no outside source is declared")
                if (name, i.name) in linked and i.name in ext:
                    bad.append(f"{name}.{i.name}: declared both linked and external")
            for stale in set(ext) - {i.name for i in table.inputs}:
                bad.append(f"{name}.{stale}: declared external but is not an input")
            bad += [f"{name}: {p}" for p in table.problems()]
        bad += self._loop_problems(tables)
        bad += self.environment_problems(tables)
        return bad

    def environment_problems(self, tables: Mapping[str, Machine]) -> list[str]:
        """What is wrong with the environment rules: an input that is not one of the machines', an expression that
        does not read, or a name that is not ``<machine>_<variable>`` of a machine of the coupling."""
        known = {f"{n}_{v}" for n, t in tables.items() for v in (*t.names, *t.derived)} | {"True", "False"}
        bad: list[str] = []
        for key, expr in self.environment.items():
            machine, _, inp = key.partition(".")
            if machine not in tables or inp not in {i.name for i in tables[machine].inputs}:
                bad.append(f"environment {key}: not an input of a machine of the coupling")
                continue
            try:
                bad += [f"environment {key}: {n} in {expr!r} is not a variable" for n in sorted(names_in(expr) - known)]
            except (SyntaxError, ValueError) as exc:
                bad.append(f"environment {key}: {exc}")
        return bad

    def allows(self, machine: str, inp: str, states: Mapping[str, State], tables: Mapping[str, Machine]) -> bool:
        """Whether the outside may give ``machine`` the input ``inp`` when the machines are in ``states``."""
        expr = self.environment.get(f"{machine}.{inp}")
        if expr is None:
            return True
        env = {f"{n}_{k}": v for n, t in tables.items() if n in states for k, v in t.env(states[n]).items()}
        try:
            return bool(evaluate(expr, env))
        except (KeyError, ValueError):  # it names a machine that is not here: the rule has nothing to say
            return True

    def needs(self, tables: Mapping[str, Machine] | None = None) -> dict[str, tuple[str, ...]]:
        """What each machine needs, derived from the syncs it joins: the output side of a link (or the machine that
        offers a veto) owns the transition and the input side joins it, so the joiner needs the owner. A link marked
        feedback is left out: it closes a loop. Nothing is written about needs anywhere."""
        tables = dict(tables) if tables is not None else self.tables()
        out: dict[str, list[str]] = {n: [] for n in tables}
        for (src, _o), (dst, _i) in (*self.links, *self.vetoes):
            if ((src, _o), (dst, _i)) in self.feedback or src not in tables or dst not in tables:
                continue
            if src not in out[dst]:
                out[dst].append(src)
        return {n: tuple(v) for n, v in out.items()}

    def _loop_problems(self, tables: Mapping[str, Machine]) -> list[str]:
        """A loop of syncs with no feedback marked has no layer; a feedback marked on no loop says nothing."""
        needs = self.needs(tables)
        layers = self.layers(tables)
        bad = [
            f"{name}: its syncs form a loop with no feedback marked, so it has no layer"
            for name in tables
            if name not in layers
        ]

        def reaches(start: str, goal: str) -> bool:  # does ``start`` need (transitively) ``goal``?
            seen, todo = set(), [start]
            while todo:
                at = todo.pop()
                if at == goal:
                    return True
                if at not in seen:
                    seen.add(at)
                    todo += needs.get(at, ())
            return False

        for (src, o), (dst, i) in self.feedback:
            if src in tables and dst in tables and not reaches(src, dst):
                bad.append(f"feedback {src}.{o} -> {dst}.{i}: it closes no loop, so it is not feedback")
        return bad

    def layers(self, tables: Mapping[str, Machine] | None = None) -> dict[str, int]:
        """The layer of each machine, from what it needs: 1 for a machine that needs none, and one above the highest
        machine it needs for the others. No layer is written anywhere: put a machine in between and the ones above it
        move up. A machine in a loop of syncs with no feedback marked has no layer (:meth:`problems` says so)."""
        tables = dict(tables) if tables is not None else self.tables()
        needs = self.needs(tables)
        out: dict[str, int] = {}

        def climb(name: str, path: tuple[str, ...]) -> int | None:
            if name in out:
                return out[name]
            if name in path or name not in tables:
                return None
            below = [climb(n, (*path, name)) for n in needs.get(name, ())]
            if any(b is None for b in below):
                return None
            out[name] = 1 + max(below, default=0)
            return out[name]

        for name in tables:
            climb(name, ())
        return out

    def api_problems(self, tables: Mapping[str, Machine] | None = None) -> list[str]:
        """What is wrong with the API vocabulary (``mas.runtime.contracts.apis``) against the machines.

        Every external input of a machine has exactly one owner: a plugin API that drives it, or the host alone (the
        clock, the lifecycle, a person). An API drives only inputs that exist, and no API drives a host-only input."""
        from mas.runtime.contracts.apis import ALL, HOST_ONLY

        tables = dict(tables) if tables is not None else self.tables()
        inputs = {name: {i.name for i in table.inputs} for name, table in tables.items()}
        bad: list[str] = []
        host = {name for names in HOST_ONLY.values() for name in names}
        drives: dict[str, list[str]] = {}
        for spec in ALL.values():
            for name in spec.drives:
                if name != "-":
                    drives.setdefault(name, []).append(spec.full)
        for name, apis in drives.items():
            machine, _, inp = name.partition(".")
            if name in host:
                bad.append(f"{', '.join(apis)} drives {name}, which only the host may feed")
            has = machine in tables and inp in inputs[machine]
            if machine in tables and not has and name not in self.no_input:
                bad.append(f"{', '.join(apis)} drives {name}: {machine} has no input {inp!r}")
            if has and name in self.no_input:
                bad.append(f"{name} is listed as having no input, but {machine} has one: drop it from no_input")
        for name, base in self.variant_of.items():
            if name.partition(".")[0] in tables and base not in drives:
                bad.append(f"{name} is a variant of {base}, which no plugin API drives")
        for name in host:
            machine, _, inp = name.partition(".")
            if machine in tables and inp not in inputs[machine]:
                bad.append(f"host-only {name}: {machine} has no input {inp!r}")
        for machine in tables:
            if machine in self.extra:  # a plugin's own machine: its file names the source of each input it takes
                continue
            for inp in self.external.get(machine, {}):
                name = self.variant_of.get(f"{machine}.{inp}", f"{machine}.{inp}")
                if name not in host and name not in drives:
                    bad.append(f"{name}: an external input that no plugin API drives and the host does not claim")
        return bad

    def assemble(self, brought: Mapping[str, Machine] | None = None) -> Coupling:
        """The coupling of the machines it names and of ``brought`` (the machines of the wired plugins), with the
        links, the external sources and the plugin kinds each machine states in its own file added to what the
        coupling file says. Nothing is written about a machine anywhere but in its own file: adding a machine
        edits no runtime file. The order of delivery is the order of the machines, then of their links."""
        extra = {**self.extra, **(brought or {})}
        names = (*self.machines, *(n for n in extra if n not in self.machines))
        tables = Coupling(**{**self.__dict__, "machines": names, "extra": extra}).tables()
        links = list(self.links)
        vetoes = list(self.vetoes)
        feedback = set(self.feedback)
        pools = set(self.pools)
        external = {m: dict(w) for m, w in self.external.items()}
        of_kind = {k: list(v) for k, v in self.of_kind.items()}
        for name, table in tables.items():
            for src, dst in table.links:
                (sm, so), (dm, di) = src.split(".", 1), dst.split(".", 1)
                if ((sm, so), (dm, di)) not in links:
                    links.append(((sm, so), (dm, di)))
            for src, dst, _answers in table.vetoes:
                (sm, so), (dm, di) = src.split(".", 1), dst.split(".", 1)
                if ((sm, so), (dm, di)) not in vetoes:
                    vetoes.append(((sm, so), (dm, di)))
            for src, dst in table.feedback:
                (sm, so), (dm, di) = src.split(".", 1), dst.split(".", 1)
                feedback.add(((sm, so), (dm, di)))
            for src, dst in table.pools:
                (sm, so), (dm, di) = src.split(".", 1), dst.split(".", 1)
                pools.add(((sm, so), (dm, di)))
            for who, inputs in table.external:
                for n in inputs:
                    external.setdefault(name, {})[n] = who
            for kind in table.brought_by:
                if name not in of_kind.setdefault(kind, []):
                    of_kind[kind].append(name)
        return replace(
            self,
            machines=names,
            links=tuple(links),
            vetoes=tuple(vetoes),
            feedback=frozenset(feedback),
            pools=frozenset(pools),
            external=external,
            of_kind={k: tuple(v) for k, v in of_kind.items()},
            extra=extra,
        )

    def machines_for(self, kinds: set[str]) -> list[str]:
        """The machines the plugin kinds of a spec bring, in a stable order."""
        names: list[str] = []
        for kind in sorted(kinds):
            names += [n for n in self.of_kind.get(kind, ()) if n not in names]
        return names

    def links_among(self, names: list[str]) -> list[dict[str, str]]:
        """The declared links and vetoes whose two machines are both in ``names``."""
        wires = [{"from": f"{s}.{o}", "to": f"{d}.{i}"} for (s, o), (d, i) in self.links if s in names and d in names]
        return wires + [
            {"from": f"{s}.{o}", "to": f"{d}.{i}", "role": "veto"}
            for (s, o), (d, i) in self.vetoes
            if s in names and d in names
        ]

    def network(self, tables: Mapping[str, Machine] | None = None) -> Network:
        return Network(self, tables)


def from_dict(data: Mapping[str, Any]) -> Coupling:
    if data.get("schema") != "coupling/v1":
        raise ValueError(f"schema must be 'coupling/v1', not {data.get('schema')!r}")
    extra = set(data) - {
        "schema",
        "name",
        "doc",
        "machines",
        "links",
        "external",
        "of_kind",
        "variant_of",
        "no_input",
        "routes",
        "environment",
    }
    if extra:
        raise ValueError(f"unknown keys {sorted(extra)}")
    links = []
    for link in data.get("links") or ():
        (sm, so), (dm, di) = (str(link["from"]).split(".", 1), str(link["to"]).split(".", 1))
        links.append(((sm, so), (dm, di)))
    ext: dict[str, dict[str, str]] = {}
    for machine, who in dict(data.get("external") or {}).items():
        for source, names in dict(who).items():
            for n in names:
                ext.setdefault(str(machine), {})[str(n)] = str(source)
    routes = {}
    for src, dst in dict(data.get("routes") or {}).items():
        (sm, si), (dm, di) = str(src).split(".", 1), str(dst).split(".", 1)
        routes[(sm, si)] = (dm, di)
    return Coupling(
        name=str(data["name"]),
        machines=tuple(str(m) for m in data.get("machines") or ()),
        links=tuple(links),
        external=ext,
        of_kind={str(k): tuple(str(m) for m in v) for k, v in dict(data.get("of_kind") or {}).items()},
        doc=str(data.get("doc", "")).strip(),
        variant_of={str(k): str(v) for k, v in dict(data.get("variant_of") or {}).items()},
        no_input={str(k): str(v) for k, v in dict(data.get("no_input") or {}).items()},
        routes=routes,
        environment={str(k): str(v) for k, v in dict(data.get("environment") or {}).items()},
    )


def load_coupling(name_or_path: str | Path = "host") -> Coupling:
    """The coupling called ``name`` (``specs/couplings/<name>.yaml``) or the file at a path, assembled with what the
    machines it names say about their own wiring (:meth:`Coupling.assemble`)."""
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    path = Path(name_or_path)
    if not path.suffix:
        path = COUPLINGS / f"{name_or_path}.yaml"
    data = safe_yaml_load(path.read_text(encoding="utf-8"), source=str(path))
    try:
        coupling = replace(from_dict(data), base=path.parent).assemble()
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    from mas.runtime.machines import checks

    return checks.verify_coupling(coupling)


def plugin_machine_files(module_file: str | Path) -> list[Path]:
    """Where a plugin ships its machines: ``<module>.machine.yaml`` next to ``<module>.py``, and in the folder of a
    package ``machine.yaml`` and every ``*.machine.yaml``. Empty when it ships none."""
    module_file = Path(module_file)
    found = [module_file.with_name(f"{module_file.stem}.machine.yaml")]
    if module_file.name == "__init__.py":
        found += [module_file.with_name("machine.yaml"), *sorted(module_file.parent.glob("*.machine.yaml"))]
    return sorted({p for p in found if p.is_file()})


@dataclass(frozen=True)
class Delivery:
    """One input delivered to one machine and what it said."""

    machine: str
    input: str
    out: str
    accepted: bool


class Network:
    """Machines run together: one state each, inputs delivered along the links in a fixed order."""

    def __init__(self, coupling: Coupling, tables: Mapping[str, Machine] | None = None) -> None:
        self.coupling = coupling
        self.tables = dict(tables) if tables is not None else coupling.tables()
        self.states: dict[str, State] = {n: m.initial() for n, m in self.tables.items()}
        self._out: dict[Port, list[Port]] = {}
        for src, dst in coupling.links:
            self._out.setdefault(src, []).append(dst)

    def feed(self, machine: str, inp: str, **params: Any) -> list[Delivery]:
        """Give ``machine`` an input from outside (or the input it is routed to), then deliver what it says; the whole
        trace, first to last."""
        trace: list[Delivery] = []
        machine, inp = self.coupling.routes.get((machine, inp), (machine, inp))
        todo: deque[tuple[str, str, dict[str, Any]]] = deque([(machine, inp, params)])
        while todo:
            if len(trace) >= HOP_LIMIT:
                raise RuntimeError(f"{self.coupling.name}: more than {HOP_LIMIT} deliveries; the links form a loop")
            name, i, p = todo.popleft()
            table = self.tables[name]
            params = table.params_for(**p) if p else None
            before = self.states[name]
            nxt, out, accepted = table.run(before, i, params)
            self.states[name] = nxt
            trace.append(Delivery(name, i, str(out), accepted))
            for part in (*str(out).split("+"), *table.signals(before, i, params)):
                todo.extend((dst, di, {}) for dst, di in self._out.get((name, part), ()))
        return trace

    def encode(self) -> dict[str, dict[str, Any]]:
        return {n: self.tables[n].encode(s) for n, s in self.states.items()}

    def decode(self, data: Mapping[str, Mapping[str, Any]]) -> None:
        self.states = {n: self.tables[n].decode(data[n]) for n in self.tables}
