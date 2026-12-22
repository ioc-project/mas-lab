#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The policy compiler conformance kit.

A policy compiler reads one team-level policy and writes, for every agent, the ``machine/v1`` tables it runs, the
``carries:`` that join the tables of different agents and the ``communication.peers`` it may send to. It is an
untrusted generator, so the kit does not read what it wrote as a promise: it reads each table with the runtime's own
loader, holds it to the checks of a hand-written one, hands the whole team to the whole-team checks behind
``mas-ctl verify --mas`` (WM-1 to WM-4: the budget handed between agents is conserved, messages whose order matters
have one ordered sender, no ring of agents waits on each other) and then *drives the tables* with the facts of the
policy it compiled: each delegation hands on its slice and the receiver takes it, a step begins only once the steps it
follows are done (across agents too), a step that needs an approval is done only by the approval, and each agent may
send to exactly the peers the policy allows.

The facts come from the documents of the compiler's own ``EXAMPLES`` read by the kit (``team-policy/v1``), or from the
``expect`` of an example for a compiler of another format; a compiler that declares no example, or no document it must
refuse, is not checked, and that is a failure.

Run it from the command line, ``mas-ctl verify --plugin policy_compiler team``, or in pytest::

    class TestMyCompiler(PolicyCompilerConformance):
        plugin_class = MyCompiler
"""

from __future__ import annotations

import copy
import importlib
import itertools
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from mas.runtime.contracts.carried import CarriedRefusal
from mas.runtime.machines import spec
from mas.runtime.machines.carry import Carrier
from mas.runtime.spec.yaml_errors import safe_yaml_load
from mas.testkit.contracts.base import make_registry, run_all
from mas.testkit.contracts.policy_importer import _watched

INVARIANTS, invariant = make_registry()

FORMAT = "team-policy/v1"
_MODULES = itertools.count(1)


@dataclass(frozen=True)
class Facts:
    """What a compiled team must be, read from the policy and not from what the compiler wrote."""

    agents: tuple[str, ...]
    funded: dict[str, int]
    slices: dict[tuple[str, str], int]
    peers: dict[str, set[str]]
    waits: dict[str, set[str]]
    steps: list[dict[str, Any]] = field(default_factory=list)


def facts_of(document: Mapping[str, Any]) -> Facts:
    """The facts of a ``team-policy/v1`` document, read here on its own (the kit trusts nothing the compiler says)."""
    agents = tuple(sorted(document["agents"]))
    funded = {a: int(v["funded"]) for a, v in document["agents"].items() if v and v.get("funded")}
    slices = {(d["from"], d["to"]): int(d["slice"]) for d in document.get("delegations") or ()}
    steps = [
        {
            "id": s["id"],
            "agent": s["agent"],
            "after": [s["after"]] if isinstance(s.get("after"), str) else list(s.get("after") or ()),
            "role": (s.get("approval") or {}).get("role", ""),
        }
        for s in document.get("steps") or ()
    ]
    owner = {s["id"]: s["agent"] for s in steps}
    edges = set(slices) | {(d["from"], d["to"]) for d in document.get("sends") or ()}
    edges |= {(owner[a], s["agent"]) for s in steps for a in s["after"] if owner[a] != s["agent"]}
    peers = {a: {b for x, b in edges if x == a} for a in agents}
    waits = {a: set(peers[a]) if any(x == a for x, _ in slices) else set() for a in agents}
    return Facts(agents, funded, slices, peers, waits, steps)


@dataclass
class Compiled:
    """The files of one compilation, read."""

    files: dict[str, str]
    tables: dict[str, dict[str, spec.Machine]] = field(default_factory=dict)
    policy: dict[str, dict[str, Any]] = field(default_factory=dict)

    def machine(self, agent: str, name: str) -> spec.Machine:
        return self.tables[agent][name]


@dataclass
class PolicyCompilerSubject:
    make: Callable[[], Any]
    name: str

    def compiler(self) -> Any:
        return self.make()

    def examples(self) -> list[dict[str, Any]]:
        found = list(getattr(self.compiler(), "EXAMPLES", None) or [])
        assert found, "it declares no EXAMPLES: give team policies it understands"
        for ex in found:
            assert isinstance(ex.get("document"), dict), "an example has a `document` mapping"
        return found

    def refused(self) -> list[dict[str, Any]]:
        found = list(getattr(self.compiler(), "UNSUPPORTED", None) or [])
        assert found, (
            "it declares no UNSUPPORTED: give documents with a construct it must refuse, each naming `construct`"
        )
        return found

    def files(self, document: Mapping[str, Any], compiler: Any = None) -> dict[str, str]:
        return (compiler or self.compiler()).compile(copy.deepcopy(dict(document)))

    def compiled(self, document: Mapping[str, Any]) -> Compiled:
        files = self.files(document)
        out = Compiled(files)
        for path, text in files.items():
            where = PurePosixPath(path)
            assert not where.is_absolute() and ".." not in where.parts, f"{path}: a path is relative and stays inside"
            if path.endswith(".machine.yaml"):
                try:
                    machine = spec.loads(text).check()
                except (ValueError, KeyError, TypeError, SyntaxError) as exc:
                    raise AssertionError(f"{path}: the runtime's loader refuses it: {exc}") from exc
                bad = machine.problems()
                assert not bad, f"{path}: {bad[0]}"
                out.tables.setdefault(where.parts[0], {})[machine.name] = machine
            elif path.endswith(".yaml"):
                data = safe_yaml_load(text)
                assert isinstance(data, dict), f"{path}: a file of the team is a mapping"
                if where.name == "policy.yaml":
                    out.policy[where.parts[0]] = data
            else:
                raise AssertionError(f"{path}: only YAML files are written")
        return out

    def cases(self) -> list[tuple[dict[str, Any], Facts]]:
        return [(ex["document"], facts_of(ex["document"])) for ex in self.examples()]


@invariant("PC-01", "It declares a format, team policies it understands, and documents it must refuse.")
def _declares(s: PolicyCompilerSubject) -> None:
    fmt = getattr(s.compiler(), "FORMAT", "")
    assert isinstance(fmt, str) and fmt, "it declares no FORMAT"
    s.examples()
    s.refused()


@invariant(
    "PC-02",
    "Every example compiles to files inside the output folder: each table is read by the runtime's loader and is well "
    "formed and total, each other file is a YAML mapping, and `team.yaml` lists every file with its digest.",
)
def _files(s: PolicyCompilerSubject) -> None:
    import hashlib

    for doc, _facts in s.cases():
        out = s.compiled(doc)
        assert out.tables, "an example compiled to no table"
        summary = safe_yaml_load(out.files["team.yaml"]) if "team.yaml" in out.files else None
        assert isinstance(summary, dict), "it writes no `team.yaml` that lists the files"
        listed = summary.get("files") or {}
        written = {p for p in out.files if p != "team.yaml"}
        assert set(listed) == written, f"team.yaml lists {sorted(listed)}, the files are {sorted(written)}"
        for path in written:
            assert listed[path] == hashlib.sha256(out.files[path].encode()).hexdigest(), f"{path}: digest is stale"


@invariant("PC-03", "Every table keeps the properties it declares, and each is stated in plain words.")
def _properties(s: PolicyCompilerSubject) -> None:
    for doc, _facts in s.cases():
        for agent, tables in s.compiled(doc).tables.items():
            for machine in tables.values():
                assert machine.properties, f"{agent}: {machine.name} declares no property: nothing restates its rules"
                for prop in machine.properties:
                    assert prop.kind == "invariant" or len(prop.doc.split()) >= 4, (
                        f"{agent}: {machine.name} property {prop.name} has no sentence in words"
                    )
                broken = spec.check_properties(machine)
                assert not broken, f"{agent}: {broken[0]}"


class _Shipped:
    """The compiled tables as the plugins of each agent ship them: a package with its ``*.machine.yaml`` on the path,
    which is how ``mas-ctl verify --mas`` finds them."""

    def __init__(self, out: Compiled) -> None:
        self.out = out
        self.dir = Path(tempfile.mkdtemp(prefix="mas-kit-compiler-"))
        self.names: dict[str, str] = {}

    def __enter__(self) -> _Shipped:
        n = next(_MODULES)
        for agent in self.out.tables:
            module = f"mas_kit_compiled_{n}_{agent}"
            package = self.dir / module
            package.mkdir()
            (package / "__init__.py").write_text("class Plugin: ...\n")
            for path, text in self.out.files.items():
                if path.startswith(f"{agent}/") and path.endswith(".machine.yaml"):
                    (package / PurePosixPath(path).name).write_text(text)
            self.names[agent] = module
        sys.path.insert(0, str(self.dir))
        importlib.invalidate_caches()
        return self

    def __exit__(self, *_exc: object) -> None:
        sys.path.remove(str(self.dir))
        for module in self.names.values():
            for loaded in [m for m in sys.modules if m == module or m.startswith(module + ".")]:
                del sys.modules[loaded]
        shutil.rmtree(self.dir, ignore_errors=True)

    def specs(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for agent in self.out.policy:
            comm = dict(self.out.policy[agent].get("communication") or {})
            if agent in self.names:
                comm["receive_api"] = {"ref": f"{self.names[agent]}:Plugin"}
            out[agent] = {"design_pattern": "react", "communication": comm}
        return out


@invariant(
    "PC-04",
    "The compiled team passes the whole-team checks of `mas-ctl verify --mas` (WM-1 to WM-4: no result is violated "
    "or unproven) and the tables the agents ship are accepted as they are.",
)
def _whole_team(s: PolicyCompilerSubject) -> None:
    from mas.testkit import verify

    for doc, _facts in s.cases():
        out = s.compiled(doc)
        with _Shipped(out) as shipped:
            specs = shipped.specs()
            agents = {a: {"plugins": verify.plugins_of(sp)} for a, sp in specs.items()}
            problems = [p for item in agents.values() for p in verify.shipped_machine_problems(item)]
            assert not problems, problems[0]
            whole = verify.whole_report(agents, specs, {})
            from mas.testkit import whole_mas

            bad = whole_mas.problems_of(whole)
            assert not bad, bad[0]
            assert {r["id"] for r in whole["rows"]} == set(whole_mas.CHECKS), "a whole-team check did not run"


@invariant(
    "PC-05",
    "Each agent may send to exactly the peers the policy allows, and waits for its peers exactly when it delegates: "
    "no peer is missing, none is added, and a link of the policy is never reversed.",
)
def _peers(s: PolicyCompilerSubject) -> None:
    from mas.testkit import verify

    for doc, facts in s.cases():
        out = s.compiled(doc)
        assert set(out.policy) == set(facts.agents), f"agents are {sorted(out.policy)}, not {list(facts.agents)}"
        for agent in facts.agents:
            comm = out.policy[agent].get("communication") or {}
            got = {p if isinstance(p, str) else p["id"] for p in comm.get("peers") or ()}
            assert got == facts.peers[agent], (
                f"{agent}: peers are {sorted(got)}, the policy allows {sorted(facts.peers[agent])}"
            )
            waits = verify.waits_on({"design_pattern": "react", "communication": comm})
            assert waits == facts.waits[agent], (
                f"{agent}: waits for {sorted(waits)}, the policy has it wait for {sorted(facts.waits[agent])}"
            )


def _carrier(out: Compiled, agent: str, name: str, **params: Any) -> Carrier:
    assert name in out.tables.get(agent, {}), f"{agent}: it has no {name} table"
    machine = out.machine(agent, name)
    assert machine.carries, f"{agent}: its {name} table carries nothing"
    return Carrier(machine, **{k: v for k, v in params.items() if k in machine.params})


def _order(facts: Facts) -> list[str]:
    left, done = list(facts.agents), []
    while left:
        ready = [a for a in left if all(x in done for (x, y) in facts.slices if y == a)]
        assert ready, "the delegations of the policy are a ring"
        done += ready
        left = [a for a in left if a not in ready]
    return done


@invariant(
    "PC-06",
    "Each delegation hands on exactly its slice and the receiving table takes it: the host is told the funding and "
    "the slices of the policy, driven in order the team's tokens stay what was funded, and a slice that is not held "
    "is refused.",
)
def _slices(s: PolicyCompilerSubject) -> None:
    for doc, facts in s.cases():
        out = s.compiled(doc)
        for agent in facts.agents:
            given = out.policy[agent].get("budget") or {}
            assert given.get("total", 0) == facts.funded.get(agent, 0), (
                f"{agent}: funded with {given.get('total', 0)}, the policy funds {facts.funded.get(agent, 0)}"
            )
            mine = {b: v for (a, b), v in facts.slices.items() if a == agent}
            assert (given.get("slices") or {}) == mine, (
                f"{agent}: slices are {given.get('slices') or {}}, the policy hands {mine}"
            )
        carriers: dict[str, Carrier] = {
            agent: _carrier(out, agent, "budget")
            for agent in facts.agents
            if {a for e in facts.slices for a in e} >= {agent}
        }
        for agent, c in carriers.items():
            total = facts.funded.get(agent)
            if total:
                c.state = c.machine.run(c.state, "fund", c.machine.params_for(total=total))[0]
        for agent in _order(facts):
            for (a, b), size in sorted(facts.slices.items()):
                if a != agent:
                    continue
                assert a in carriers and b in carriers, f"{a} -> {b}: a table of the budget is missing"
                carriers[a].params["slice_size"] = size
                try:
                    sent = carriers[a].outgoing()
                except CarriedRefusal as exc:
                    raise AssertionError(f"{a} -> {b}: the table does not hand on {size}: {exc}") from exc
                assert sent.carried == {"budget.slice": size}, f"{a} -> {b}: it carries {sent.carried}, not {size}"
                carriers[a].commit(sent)
                try:
                    carriers[b].admit(sent.carried)
                except CarriedRefusal as exc:
                    raise AssertionError(f"{a} -> {b}: the receiving table refuses {size}: {exc}") from exc
        env = {a: c.machine.env(c.state) for a, c in carriers.items()}
        for agent, e in env.items():
            gets = sum(v for (_, b), v in facts.slices.items() if b == agent)
            gives = sum(v for (a, _), v in facts.slices.items() if a == agent)
            want = facts.funded.get(agent, 0) + gets - gives
            assert e["held"] == want, f"{agent}: holds {e['held']} after the delegations, the policy leaves it {want}"
            assert e["held"] + e["handed"] + e["spent"] == e["funded"] + e["received"], f"{agent}: tokens were lost"
        assert sum(e["held"] for e in env.values()) == sum(facts.funded.values()), (
            "the team's tokens are not what it was funded"
        )
        for a, _b in facts.slices:
            over = carriers[a]
            over.params["slice_size"] = env[a]["held"] + 1
            try:
                over.outgoing()
            except CarriedRefusal:
                continue
            raise AssertionError(f"{a}: it hands on a slice of {env[a]['held'] + 1} that it does not hold")


def _feed(machine: spec.Machine, state: tuple, inp: str, **params: Any) -> tuple[tuple, str, bool]:
    return machine.run(state, inp, machine.params_for(**params) if params else None)


def _values(machine: spec.Machine) -> list[str]:
    return list(next(c.values for c in machine.carries if c.name == "done"))


def _predecessors(
    out: Compiled, facts: Facts, agent: str, step: dict[str, Any], state: tuple, *, skip: str = ""
) -> tuple:
    """The state with every step ``step`` follows done (the one ``skip`` names left out): a step of the agent is run,
    a step of another agent is heard."""
    machine = out.machine(agent, "workflow")
    owner = {s["id"]: s["agent"] for s in facts.steps}
    by_id = {s["id"]: s for s in facts.steps}
    for a in step["after"]:
        if a == skip:
            continue
        if owner[a] == agent:
            state = _make_done(out, facts, agent, by_id[a], state)
        else:
            state, _out, ok = _feed(machine, state, "heard", done=_values(machine).index(a))
            assert ok, f"{agent}: it does not take {a} from another agent"
    return state


def _make_done(out: Compiled, facts: Facts, agent: str, step: dict[str, Any], state: tuple) -> tuple:
    """The state of ``agent``'s workflow once ``step`` is done, the steps it follows first."""
    machine = out.machine(agent, "workflow")
    state = _predecessors(out, facts, agent, step, state)
    for inp in (f"begin_{step['id']}", f"finish_{step['id']}", f"approve_{step['id']}"):
        if machine.env(state)[step["id"]] == "done":
            break
        if inp.startswith("approve_") and not step["role"]:
            break
        state, got, ok = _feed(machine, state, inp)
        assert ok, f"{agent}: {inp} is refused ({got}) when the step's turn has come"
    return state


@invariant(
    "PC-07",
    "A step begins only once the steps it follows are done, those of another agent included: it is refused before, "
    "refused with any one of them missing, accepted with all of them, and the announcement of a step done reaches the "
    "agents that follow it.",
)
def _order_of_steps(s: PolicyCompilerSubject) -> None:
    for doc, facts in s.cases():
        out = s.compiled(doc)
        for step in facts.steps:
            agent = step["agent"]
            assert "workflow" in out.tables.get(agent, {}), f"{agent}: it has no workflow table for {step['id']}"
            machine = out.machine(agent, "workflow")
            begin = f"begin_{step['id']}"
            for missing in ("", *step["after"]):
                state = _predecessors(out, facts, agent, step, machine.initial(), skip=missing)
                got = _feed(machine, state, begin)
                if missing:
                    assert not got[2], f"{step['id']}: it begins without {missing} done ({got[1]})"
                else:
                    assert got[2], f"{step['id']}: it is refused with everything it follows done ({got[1]})"
        for step in facts.steps:  # the announcement: the owner says it, the follower hears it
            for later in (t for t in facts.steps if step["id"] in t["after"] and t["agent"] != step["agent"]):
                owner = _carrier(out, step["agent"], "workflow")
                owner.state = _make_done(out, facts, step["agent"], step, owner.state)
                try:
                    sent = owner.outgoing()
                except CarriedRefusal as exc:
                    raise AssertionError(f"{step['agent']}: {step['id']} is done and not announced: {exc}") from exc
                assert sent.carried == {"workflow.done": step["id"]}, f"it announces {sent.carried}, not {step['id']}"
                heard = _carrier(out, later["agent"], "workflow")
                heard.admit(sent.carried)
                assert heard.machine.env(heard.state)[f"{step['id']}_seen"] == "yes", (
                    f"{later['agent']}: it did not take that {step['id']} is done"
                )


@invariant(
    "PC-08",
    "A step that needs an approval is done only by it: finishing leaves it awaiting, nothing is announced, an "
    "approval before the step ran is refused, a rejection sends it back, and the role that approves is the policy's.",
)
def _approvals(s: PolicyCompilerSubject) -> None:
    for doc, facts in s.cases():
        out = s.compiled(doc)
        for step in (x for x in facts.steps if x["role"]):
            agent, sid = step["agent"], step["id"]
            assert (out.policy[agent].get("approvals") or {}).get(sid) == step["role"], (
                f"{agent}: {sid} is approved by {(out.policy[agent].get('approvals') or {}).get(sid)!r}, "
                f"the policy says {step['role']!r}"
            )
            machine = out.machine(agent, "workflow")
            before = _predecessors(out, facts, agent, step, machine.initial())
            assert not _feed(machine, before, f"approve_{sid}")[2], f"{sid}: it is approved before it ran"
            state = _feed(machine, before, f"begin_{sid}")[0]
            assert not _feed(machine, state, f"approve_{sid}")[2], f"{sid}: it is approved while it runs"
            state = _feed(machine, state, f"finish_{sid}")[0]
            assert machine.env(state)[sid] != "done", f"{sid}: finishing it is enough: no approval was needed"
            if any(i.name == "announce" for i in machine.inputs):
                assert not _feed(machine, state, "announce")[2], f"{sid}: it is announced before it is approved"
            sent = _feed(machine, state, f"reject_{sid}")
            assert sent[2] and machine.env(sent[0])[sid] == "pending", f"{sid}: a rejection does not send it back"
            assert machine.env(_feed(machine, state, f"approve_{sid}")[0])[sid] == "done", (
                f"{sid}: it is not done when approved"
            )


@invariant(
    "PC-09",
    "A document it does not understand is refused and the error names the construct; so are a key it does not "
    "know and an empty document: nothing is ignored.",
)
def _refuses_by_name(s: PolicyCompilerSubject) -> None:
    for bad in s.refused():
        try:
            s.files(bad["document"])
        except ValueError as exc:
            assert str(bad["construct"]) in str(exc), (
                f"it refused {bad['document']} without naming {bad['construct']!r}: {exc}"
            )
        else:
            raise AssertionError(f"it compiled a document that holds {bad['construct']!r}: the construct was ignored")
    for ex in s.examples():
        try:
            s.files({**ex["document"], "__nope__": 1})
        except ValueError as exc:
            assert "__nope__" in str(exc), f"it refused an unknown key without naming it: {exc}"
        else:
            raise AssertionError("it compiled a document with a key it does not know")
    try:
        s.files({})
    except ValueError:
        return
    raise AssertionError("it compiled an empty document: silence is not a policy")


def _shuffled(value: Any) -> Any:
    """The same document with the keys of every mapping in the other order (a list keeps its order: it means one)."""
    if isinstance(value, dict):
        return {k: _shuffled(v) for k, v in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_shuffled(v) for v in value]
    return value


@invariant(
    "PC-10",
    "The same document gives the same bytes from one compiler and from another, whatever the order of the keys, and "
    "is left unchanged; it reads no environment variable and writes no file: the document is all it reads.",
)
def _deterministic_and_pure(s: PolicyCompilerSubject) -> None:
    for ex in s.examples():
        doc = copy.deepcopy(ex["document"])
        first, second = s.compiler(), s.compiler()
        a = first.compile(doc)
        assert doc == ex["document"], "it changed the document it was given"
        assert a == first.compile(doc) == second.compile(doc), "two compilations of one document differ"
        assert a == second.compile(_shuffled(doc)), "the order of the keys of the document changes the files"
        with _watched() as (env, folder):
            s.files(ex["document"])
            import os

            written = os.listdir(folder)
        assert not env.asked, f"it read the environment variable {env.asked[0]!r}"
        assert not written, f"it wrote {written[0]!r}"


def run_invariants(subject: PolicyCompilerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class PolicyCompilerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> PolicyCompilerSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return PolicyCompilerSubject(cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
