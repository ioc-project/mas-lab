#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine conformance kit: the real code is checked against the table of its Mealy machine.

A machine spec (``mas/runtime/machines/specs``) is the table: states, inputs, guarded transitions, outputs, and what of
the real object is visible. This kit drives the real object through every input sequence up to a depth (breadth first, a
state reached again by another sequence is not extended again) and checks after each input that the real visible state
and the real output are the table's, that an input the table forbids is refused and changes nothing, that the table is
total and every input is fed, that the real object has no memory beyond its visible state, and that the graph the
real object makes is the table's graph. The same table is exported (``export-machine``), and a graph
an external tool dumps is compared with it (``check-graph``).

Run it from the command line, ``python -m mas.testkit.validate machine_conformance activation``, or in pytest with a
``MachineSubject``. What is bounded is in the catalogue: the depth and the counters of a table are finite, so the kit
also walks the real object at random for a long run (a fixed seed) against a table with larger counters, and
``MAS_KIT_DEEP=1`` (a nightly job) deepens every bound: the depth, the walks and the counters.

Hooks of a driver (``make()`` of the subject): ``apply(input) -> (output, accepted)``, ``visible() -> dict``,
``close()``. Optional: ``internals() -> dict`` (everything the object keeps that a table state should determine, for
MC-09) and ``timed() -> list[str]`` (what the object does by itself with the real clock, for MC-11).
"""

from __future__ import annotations

import importlib
import os
import random
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mas.testkit import machines
from mas.testkit.contracts.base import Applies, make_registry, run_all
from mas.testkit.machines import export
from mas.testkit.machines.model import Machine, Move, State, check_properties

INVARIANTS, invariant = make_registry()

DEEP = os.environ.get("MAS_KIT_DEEP", "") not in ("", "0")  # a nightly run: every bound below is raised
DEPTH = 8 if DEEP else 6  # inputs in the longest sequence driven
ALTERNATIVES = 8  # other paths kept to a state, to check the next inputs behave alike after each
WALKS, STEPS = (10, 5000) if DEEP else (6, 400)  # random walks of the real object, and inputs in each
LONG_BOUND = 40 if DEEP else 10  # counters of the long table (the exhaustive one stops at the table's own bound)
SEED = 20260101  # the walks are random but the same every time
CONTINUATIONS = 400 if DEEP else 12  # two-input continuations compared after each pair of paths to one state
CHECKS = (
    "contracts/design_pattern.py",
    "contracts/design_pattern_world.py",
    "machines/__init__.py",
    "machines/model.py",
    "machines/export.py",
    "machines/docs.py",
    "machines/activation.py",
    "machines/checkpoint.py",
    "machines/children.py",
    "machines/dp_scheduler.py",
    "machines/dp_batch.py",
    "machines/dp_batch_retry.py",
    "machines/host_flow.py",
    "machines/timer_inbox.py",
    "machines/wallet.py",
    "contracts/engine_tool_provider.py",
    "contracts/machine_drivers.py",
)


def _key(visible: dict[str, Any]) -> tuple:
    return tuple(sorted(visible.items()))


@dataclass
class Record:
    """One input fed to the real object after a path, and what the table says."""

    path: tuple[str, ...]
    inp: str
    expected: Move
    expected_visible: dict[str, Any]
    out: str
    accepted: bool
    visible: dict[str, Any]
    before: dict[str, Any]

    @property
    def where(self) -> str:
        return f"after {list(self.path) or 'nothing'} the input {self.inp}"


@dataclass
class Node:
    path: tuple[str, ...]
    state: State
    visible: dict[str, Any]


@dataclass
class Exploration:
    records: list[Record] = field(default_factory=list)
    nodes: dict[tuple, Node] = field(default_factory=dict)
    alt: dict[tuple, list[tuple[str, ...]]] = field(default_factory=dict)  # other paths to a state already reached
    fed: set[str] = field(default_factory=set)
    initial: list[dict[str, Any]] = field(default_factory=list)
    raised: list[str] = field(default_factory=list)


@dataclass
class MachineSubject:
    """What the checks run on: a table, and a way to make a fresh real object for it."""

    machine: Machine
    name: str
    make: Callable[[], Any]
    depth: int = DEPTH
    cls: type | None = None  # the class of the real code, for the hash coverage check
    scaled: Callable[[int], tuple[Machine, Callable[[], Any]]] | None = None  # a table and a driver with counters n
    siblings: Callable[[], list[tuple[str, MachineSubject]]] | None = None  # other real objects of the same table
    _explored: Exploration | None = field(default=None, repr=False)

    def replay(self, path: tuple[str, ...]) -> Any:
        driver = self.make()
        try:
            for inp in path:
                driver.apply(inp)
        except BaseException:
            driver.close()
            raise
        return driver

    def explored(self) -> Exploration:
        if self._explored is None:
            self._explored = _explore(self)
        return self._explored


def _driven(m: Machine, state: State) -> list[str]:
    return [i.name for i in m.inputs if i.driven and m.in_scope(state, i.name)]


def _explore(s: MachineSubject) -> Exploration:
    m = s.machine
    ex = Exploration()
    for _ in range(2):
        fresh = s.make()
        ex.initial.append(fresh.visible())
        fresh.close()
    start = Node((), m.initial(), m.observed(m.initial()))
    ex.nodes[(_key(ex.initial[0]), start.state)] = start
    level = [start]
    for _ in range(s.depth):
        following: list[Node] = []
        for node in level:
            for inp in _driven(m, node.state):
                ex.fed.add(inp)
                expected = m.step(node.state, inp)
                driver = None
                try:
                    driver = s.replay(node.path)
                    before = driver.visible()
                    out, accepted = driver.apply(inp)
                    now = driver.visible()
                except Exception as exc:  # noqa: BLE001  (the real object raising is a finding, not a crash of the kit)
                    ex.raised.append(
                        f"after {list(node.path) or 'nothing'} the input {inp} raised {type(exc).__name__}: {exc}"
                    )
                    continue
                finally:
                    if driver is not None:
                        driver.close()
                want = m.observed(expected.state)
                ex.records.append(Record(node.path, inp, expected, want, out, accepted, now, before))
                if now != want or out != expected.out or accepted != expected.accepted:
                    continue  # a step off the table is reported, not extended
                key = (_key(now), expected.state)
                if key in ex.nodes:
                    others = ex.alt.setdefault(key, [])
                    if ex.nodes[key].path != (*node.path, inp) and len(others) < ALTERNATIVES:
                        others.append((*node.path, inp))
                    continue
                child = Node((*node.path, inp), expected.state, now)
                ex.nodes[key] = child
                following.append(child)
        level = following
    return ex


def _first(problems: list[str], limit: int = 3) -> str:
    more = f" (and {len(problems) - limit} more)" if len(problems) > limit else ""
    return "; ".join(problems[:limit]) + more


@invariant("MC-01", "After every input the real object's visible state is the one the table gives.")
def _state(s: MachineSubject) -> None:
    ex = s.explored()
    bad = [
        f"{r.where}: the object is {r.visible}, the table says {r.expected_visible}"
        for r in ex.records
        if r.visible != r.expected_visible
    ]
    bad += ex.raised
    assert not bad, _first(bad)


@invariant("MC-02", "After every input the real object's output is the one the table gives.")
def _output(s: MachineSubject) -> None:
    bad = [
        f"{r.where}: the object says {r.out!r}, the table says {r.expected.out!r}"
        for r in s.explored().records
        if r.out != r.expected.out
    ]
    assert not bad, _first(bad)


@invariant("MC-03", "An input the table forbids is refused and changes nothing; one it allows is accepted.")
def _forbidden(s: MachineSubject) -> None:
    bad = []
    for r in s.explored().records:
        if r.expected.accepted and not r.accepted:
            bad.append(f"{r.where} is allowed and was refused")
        if not r.expected.accepted and r.accepted:
            bad.append(f"{r.where} is forbidden and was accepted (output {r.out!r})")
        if not r.expected.accepted and r.visible != r.before:
            bad.append(f"{r.where} is forbidden and changed the state from {r.before} to {r.visible}")
    assert not bad, _first(bad)


@invariant("MC-04", "The table is total and deterministic, and every input it has can be fed to the real object.")
def _complete(s: MachineSubject) -> None:
    problems = s.machine.problems()
    assert not problems, "the table is not total: " + _first(problems)
    ex = s.explored()
    driven = {i.name for i in s.machine.inputs if i.driven}
    never = sorted(driven - ex.fed)
    assert not never, f"inputs the table has and the kit never fed, in any state it reached: {never}"


@invariant("MC-05", "The real object is deterministic and keeps nothing beyond its visible state.")
def _deterministic(s: MachineSubject) -> None:
    ex = s.explored()
    bad = []
    if ex.initial[0] != ex.initial[1]:
        bad.append(f"two fresh objects differ: {ex.initial[0]} and {ex.initial[1]}")
    for node in ex.nodes.values():  # the same inputs again give the same state
        driver = s.replay(node.path)
        try:
            if driver.visible() != node.visible:
                bad.append(
                    f"after {list(node.path)} a second object is {driver.visible()}, the first was {node.visible}"
                )
        finally:
            driver.close()
    for key, others in ex.alt.items():  # two paths to one visible state: every next input behaves the same
        node = ex.nodes[key]
        for other, inp in ((o, i) for o in others for i in _driven(s.machine, node.state)):
            seen = []
            for path in (node.path, other):
                driver = s.replay(path)
                try:
                    seen.append((*driver.apply(inp), driver.visible()))
                finally:
                    driver.close()
            if seen[0] != seen[1]:
                bad.append(
                    f"{inp} after {list(node.path)} gives {seen[0]}, after {list(other)} (same visible state) {seen[1]}"
                )
    assert not bad, _first(bad)


def real_graph(s: MachineSubject) -> dict[str, Any]:
    """The graph the real object made: the states it showed and the inputs between them, as ``check-graph`` reads it."""
    ex = s.explored()
    index: dict[tuple, int] = {}
    states: list[dict[str, Any]] = []

    def at(visible: dict[str, Any]) -> int:
        key = _key(visible)
        if key not in index:
            index[key] = len(states)
            states.append(dict(visible))
        return index[key]

    at(ex.initial[0])
    edges = [{"from": at(r.before), "to": at(r.visible), "input": r.inp, "output": r.out} for r in ex.records]
    return {"machine": s.machine.name, "initial": 0, "states": states, "edges": edges}


@invariant(
    "MC-06", "The graph of states and inputs the real object makes is exactly the table's, up to the depth driven."
)
def _graph(s: MachineSubject) -> None:
    names = tuple(n for n in s.machine.observe if n in s.machine.names)
    diffs = export.compare(s.machine, real_graph(s), s.depth, names=names, driven_only=True)
    assert not diffs, _first(diffs)


@invariant("MC-07", "A fresh real object is in the table's initial state.")
def _initial(s: MachineSubject) -> None:
    want = s.machine.observed(s.machine.initial())
    got = s.explored().initial
    assert got[0] == want, f"a fresh object shows {got[0]}, the table's initial state is {want}"


def _internals(driver: Any) -> Any:
    hook = getattr(driver, "internals", None)
    return hook() if callable(hook) else None


@invariant(
    "MC-08",
    "Long seeded random walks of the real object, against a table with larger counters, never leave the table.",
)
def _walks(s: MachineSubject) -> None:
    if s.scaled is not None:
        machine, make = s.scaled(LONG_BOUND)
    else:
        machine, make = s.machine, s.make
    rng = random.Random(SEED)
    seen: set[State] = {machine.initial()}
    for walk in range(WALKS):
        driver = make()
        state, trail = machine.initial(), []
        try:
            for step in range(STEPS):
                options = _driven(machine, state)
                moves = {i: machine.step(state, i) for i in options}
                fresh = [i for i in options if moves[i].state not in seen]
                if fresh and rng.random() < 0.7:  # lean to a state no walk has been in: the far counters
                    inp = rng.choice(fresh)
                elif rng.random() < 0.5:
                    inp = rng.choice([i for i in options if moves[i].state != state] or options)
                else:
                    inp = rng.choice(options)
                move = moves[inp]
                trail.append(inp)
                out, accepted = driver.apply(inp)
                where = f"walk {walk} step {step} (the input {inp} after {trail[-6:-1]})"
                assert out == move.out and accepted == move.accepted, (
                    f"{where}: the object says {out!r} ({'accepted' if accepted else 'refused'}), "
                    f"the table says {move.out!r} ({'accepted' if move.accepted else 'refused'})"
                )
                want = machine.observed(move.state)
                assert driver.visible() == want, f"{where}: the object is {driver.visible()}, the table says {want}"
                state = move.state
                seen.add(state)
        finally:
            driver.close()


def _same_after(s: MachineSubject, paths: list[tuple[str, ...]], first: str, second: str | None) -> list[Any]:
    """What each path gives after ``first`` (and ``second``): the outputs, acceptance and visible states."""
    found = []
    for path in paths:
        driver = s.replay(path)
        try:
            row = [(*driver.apply(first), driver.visible())]
            if second is not None:
                row.append((*driver.apply(second), driver.visible()))
            found.append(row)
        finally:
            driver.close()
    return found


@invariant(
    "MC-09",
    "The real object keeps nothing a table state does not determine: two paths to one state leave the same "
    "internals and answer alike to every pair of inputs after.",
)
def _hidden(s: MachineSubject) -> None:
    ex = s.explored()
    m = s.machine
    bad: list[str] = []
    rng = random.Random(SEED)
    tested = 0
    for key, others in ex.alt.items():
        node = ex.nodes[key]
        paths = [node.path, *others[: ALTERNATIVES if DEEP else 2]]
        drivers = [s.replay(p) for p in paths]
        try:
            inside = [_internals(d) for d in drivers]
        finally:
            for d in drivers:
                d.close()
        tested += inside[0] is not None
        for path, got in zip(paths[1:], inside[1:], strict=True):
            if got != inside[0]:
                bad.append(
                    f"the paths {list(node.path)} and {list(path)} reach one state and leave {inside[0]} and {got}"
                )
        pairs = []
        for first in _driven(m, node.state):
            after = m.step(node.state, first).state
            pairs += [(first, second) for second in _driven(m, after)]
        rng.shuffle(pairs)
        for first, second in pairs[:CONTINUATIONS]:
            rows = _same_after(s, paths, first, second)
            for path, row in zip(paths[1:], rows[1:], strict=True):
                if row != rows[0]:
                    bad.append(
                        f"{first} then {second} after {list(node.path)} gives {rows[0]}, after {list(path)} "
                        f"(the same visible state) {row}"
                    )
    assert not bad, _first(bad)
    assert tested or ex.alt, "no two paths of the table reach one state, so the object's memory is not looked at"


@invariant("MC-10", "Every registered design pattern follows the part of the scheduler table that fits it.")
def _patterns(s: MachineSubject) -> None:
    bad = []
    for name, other in s.siblings():
        rows = run_all(INVARIANTS, other, ["MC-01", "MC-02", "MC-03", "MC-05", "MC-06", "MC-07"])
        bad += [f"{name}: {inv} {detail}" for inv, _stmt, verdict, detail in rows if verdict not in ("ok", "skip")]
    assert not bad, _first(bad)


@invariant("MC-11", "What the real object does by itself with the real clock is what the table says it does when due.")
def _timed(s: MachineSubject) -> None:
    driver = s.make()
    try:
        bad = driver.timed()
    finally:
        driver.close()
    assert not bad, _first(bad)


def _hashed(s: MachineSubject) -> set[str]:
    """The source files the certificate of this machine hashes."""
    import mas.runtime
    import mas.testkit
    from mas.testkit import certify

    kind = certify.kind("machine_conformance")
    runtime, testkit = Path(mas.runtime.__file__).parent, Path(mas.testkit.__file__).parent
    paths = [p for part in kind.kernel for p in certify.tree_of(part, runtime)]
    paths += [testkit / part for part in kind.checks]
    paths += certify.plugin_sources(s.cls) if s.cls is not None else []
    return {str(p.resolve()) for p in paths}


def executed_files(s: MachineSubject, paths: list[tuple[str, ...]]) -> set[str]:
    """The source files of ``mas`` packages that run while the real object is driven along ``paths``."""
    own = {
        str(Path(m.__file__).resolve())
        for name, m in list(sys.modules.items())
        if name.split(".")[0] == "mas" and getattr(m, "__file__", None)
    }
    seen: set[str] = set()

    def profile(frame: Any, event: str, _arg: Any) -> None:
        if event == "call":
            seen.add(frame.f_code.co_filename)

    sys.setprofile(profile)
    threading.setprofile(profile)
    try:
        for path in paths:
            driver = s.replay(path)
            try:
                for inp in _driven(s.machine, s.machine.initial())[:1]:
                    driver.apply(inp)
                driver.visible()
            finally:
                driver.close()
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
    return {str(Path(f).resolve()) for f in seen if f} & {str(Path(f).resolve()) for f in own}


@invariant(
    "MC-13",
    "Every source file the real object runs while it is driven is in what the certificate hashes, "
    "so a change to it makes the certificate stale.",
)
def _hash_covers(s: MachineSubject) -> None:
    assert s.cls is not None, (
        "the subject must name cls, the class of the real code, to know what the certificate hashes"
    )
    ex = s.explored()
    paths = [n.path for n in ex.nodes.values()][:30]
    loose = sorted(executed_files(s, paths) - _hashed(s))
    where = [f.split("/src/")[-1] for f in loose]
    assert not loose, f"{len(loose)} file(s) run by the real object are not hashed: {_first(where, 8)}"


@invariant(
    "MC-14",
    "Every row a table encodes cites a row of the design documents that exists, and every documented row is encoded "
    "by a table or left out with a reason.",
)
def _table_matches_docs(s: MachineSubject) -> None:
    from mas.testkit.machines import spec

    assert spec.docs_dir() is not None, (
        "this check needs the repository's docs/ next to the code (docs/references/kernel-invariants.md); "
        "an installed package does not have them: run it from a checkout"
    )
    others = [machines.get(n) for n in machines.NAMES if n != s.machine.name]
    bad = spec.problems([s.machine, *others])
    assert not bad, _first(bad)


@invariant(
    "MC-15",
    "The table keeps what the design documents require of the whole machine: a turn ends, nothing leaves while "
    "paused, no queued message is lost or taken twice, no call is left behind.",
)
def _global_properties(s: MachineSubject) -> None:
    bad = check_properties(s.machine)
    assert not bad, _first(bad)


@invariant(
    "MC-16",
    "Every step the real object takes from its table is observed: an input with no event is a step nobody can see.",
)
def _observed(s: MachineSubject) -> None:
    from mas.runtime.machines import spec as engine

    name = s.machine.name
    seen: list[str] = []

    def take(machine: Any, inp: str, _before: tuple, _after: tuple, _out: Any, _accepted: bool) -> None:
        if machine.name == name:
            seen.append(inp)

    bad = []
    for node in list(s.explored().nodes.values())[:30]:
        old = engine.set_observer(take)
        driver = s.make()
        try:
            for inp in node.path:
                seen.clear()
                driver.apply(inp)
                if not seen:
                    bad.append(f"{inp} after {list(node.path[: node.path.index(inp)])} took a step with no event")
                    break
        finally:
            engine.set_observer(old)
            driver.close()
    assert not bad, _first(bad)


@invariant("MC-17", "No rule of the table can never fire: a rule no reachable state enables is wrong or left over.")
def _no_dead_rule(s: MachineSubject) -> None:
    dead = s.machine.dead_rules()
    assert not dead, f"{len(dead)} rule(s) no reachable state enables: {_first(dead)}"


def declared(subject: MachineSubject) -> set[str]:
    """The optional features of the subject: other real objects for its table, and a ``timed`` hook on its driver."""
    out = set()
    if subject.siblings is not None:
        out.add("siblings")
    driver = subject.make()
    try:
        if callable(getattr(type(driver), "timed", None)):
            out.add("timed")
        if getattr(type(driver), "native", False):
            out.add("native")  # the real object runs its table through the engine, so every step has an event
    finally:
        driver.close()
    return out


def run_invariants(subject: MachineSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("machine", declared(subject)))


# ---- the machines of MAS Lab ---------------------------------------------------------------------------------------


def load_target(target: str) -> tuple[type, str]:
    """A machine name to ``(the class of the real code it describes, its name)``; what the certificate hashes."""
    if target not in machines.NAMES:
        raise SystemExit(f"error: no machine {target!r}; the kit has {', '.join(machines.NAMES)}")
    if target == "activation":
        from mas.library.standard.lib.comm.activation import Activation

        return Activation, target
    if target == "checkpoint":
        from mas.runtime.kernel.orchestrator import RuntimeKernel

        return RuntimeKernel, target
    if target == "children":
        from mas.ctl.executor.engine_tool_context import MaterializedEngineToolContext

        return MaterializedEngineToolContext, target
    if target == "wallet":
        from mas.library.standard.lib.identity.caller import Caller

        return Caller, target
    if target in ("timer_inbox", "host_flow"):
        from mas.library.standard.lib.comm.receive_host import ReceiveHost

        return ReceiveHost, target
    from mas.testkit.validate import load_class_of

    return load_class_of("react", "design_pattern")[0], target


def _pattern_subjects() -> list[tuple[str, MachineSubject]]:
    """One real kernel per registered design pattern, each against the table that fits it."""
    from mas.runtime.registry import get_registry
    from mas.testkit.contracts import design_pattern
    from mas.testkit.machines import dp_scheduler

    drivers = importlib.import_module("mas.testkit.contracts.machine_drivers")
    registry, out = get_registry(), []
    for row in registry.list():
        if row["category"] != "design_pattern":
            continue
        name = (row.get("shortcuts") or [row["urn"]])[0]
        info = registry.resolve_by_type("design_pattern", name)
        if info is None or name == "react":
            continue
        pattern = design_pattern.subject_for(info.load_class(), name, {})
        table = dp_scheduler.VARIANTS.get(name)
        driver = lambda pattern=pattern, fold=table is None: drivers.DpSchedulerDriver(pattern, fold_noop=fold)  # noqa: E731
        out.append((name, MachineSubject((table or dp_scheduler.common)(), "dp_scheduler", driver, min(DEPTH, 5))))
    return sorted(out, key=lambda row: row[0])


def subject_for(cls: type, name: str, params: dict) -> MachineSubject:
    """The subject of a machine of MAS Lab; ``params`` may give ``depth``."""
    drivers = importlib.import_module("mas.testkit.contracts.machine_drivers")
    scaled = siblings = None
    if name == "dp_scheduler":
        from mas.testkit.contracts import design_pattern

        pattern = design_pattern.subject_for(cls, "react", {})
        make: Callable[[], Any] = lambda: drivers.DpSchedulerDriver(pattern)  # noqa: E731
        siblings = _pattern_subjects
    elif name == "activation":
        from mas.testkit.machines import activation

        make = drivers.ActivationDriver
        scaled = lambda n: (activation.build(n), lambda: drivers.ActivationDriver(n))  # noqa: E731
    elif name == "checkpoint":
        make = drivers.CheckpointDriver
    elif name == "children":
        from mas.testkit.machines import children

        make = drivers.ChildrenDriver
        scaled = lambda n: (children.build(n), lambda: drivers.ChildrenDriver(n))  # noqa: E731
    elif name == "wallet":
        from mas.testkit.machines import wallet

        make = drivers.WalletDriver
        scaled = lambda n: (wallet.build(n), lambda: drivers.WalletDriver(n))  # noqa: E731
    elif name == "dp_batch":
        from mas.testkit.contracts import design_pattern

        pattern = design_pattern.subject_for(cls, "react", {})
        make = lambda: drivers.DpBatchDriver(pattern)  # noqa: E731
    elif name == "dp_batch_retry":
        from mas.testkit.contracts import design_pattern

        pattern = design_pattern.subject_for(cls, "react", {})
        make = lambda: drivers.DpBatchRetryDriver(pattern)  # noqa: E731
    elif name == "host_flow":
        from mas.testkit.machines import host_flow

        make = drivers.HostFlowDriver
        scaled = lambda n: (host_flow.build(n), drivers.HostFlowDriver)  # noqa: E731
    else:
        make = drivers.TimerInboxDriver
    return MachineSubject(
        machines.get(name), name, make, int(params.get("depth", DEPTH)), cls=cls, scaled=scaled, siblings=siblings
    )


class MachineConformance:
    """Pytest mixin: set ``machine_name`` and ``make_driver``; every invariant runs as a test."""

    machine_name: str = ""

    def make_driver(self) -> Any:
        raise NotImplementedError

    def _subject(self) -> MachineSubject:
        return MachineSubject(machines.get(self.machine_name), self.machine_name, self.make_driver)
