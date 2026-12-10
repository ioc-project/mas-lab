#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The scenario generator conformance kit.

A scenario generator turns an experiment's design into the runs to execute: ``generate(ctx)`` gets the scenario ids,
the dataset items, the number of replicates and the design params, and returns a list of ``PlannedRun`` (scenario id,
item, replicate index). It never reads the experiment file. The host keys every result by the run's id and resumes an
experiment by regenerating the plan, so the plan must be the same every time, must name each run once, and must name
only scenarios and items the experiment has.

A generator whose design needs params is given them through ``design``: a function from the scenario ids and the
items to the params of a valid design.

Run it from the command line, ``mas-ctl verify --plugin scenario_generator cartesian``, or in pytest::

    class TestMyGenerator(ScenarioGeneratorConformance):
        plugin_class = MyGenerator
"""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import DesignContext, PlannedRun
from mas.runtime.registry import get_registry
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

Design = Callable[[list[str], list[dict]], dict]


@dataclass
class ScenarioGeneratorSubject:
    make: Callable[[], Any]
    name: str
    design: Design | None = None
    """The params of a valid design over the scenario ids and items given; ``None`` means the generator takes none."""
    scenario_ids: tuple[str, ...] = ("s0", "s1", "s2", "s3")
    """Scenario ids the contexts name (a generator that reads them from the id, such as a factorial, needs its own)."""
    bad_designs: list[dict] = field(default_factory=list)
    """Params that name a scenario or item that does not exist, or are malformed: each must be refused with a ValueError."""  # noqa: E501
    expected: Callable[[DesignContext], set[tuple[str, Any]]] | None = None
    """What the design means: the (scenario id, item id) pairs it asks for, written independently of the generator.
    ``None`` falls back on the plugin's own optional ``expected_pairs(ctx)``; with neither, SG-09 is not checked."""

    def params(self, scenarios: list[str], items: list[dict]) -> dict:
        return copy.deepcopy(self.design(scenarios, items)) if self.design else {}

    def generator(self, scenarios: list[str] | None = None, items: list[dict] | None = None) -> Any:
        """A fresh generator, configured with the design's params as the host does."""
        g = self.make()
        g.validate_params(self.params(scenarios or list(self.scenario_ids), items or _items(3)))
        return g

    def ctx(self, items: list[dict], n_runs: int) -> DesignContext:
        scenarios = list(self.scenario_ids)
        return DesignContext(scenarios, items, n_runs, self.params(scenarios, items))


def _items(n: int) -> list[dict]:
    return [{"id": f"i{k}", "question": f"q{k}", "nested": {"k": [k, None]}, "scenarios": None} for k in range(n)]


def _cases(s: ScenarioGeneratorSubject) -> list[tuple[str, DesignContext]]:
    return [
        ("one item, one replicate", s.ctx(_items(1), 1)),
        ("three items, one replicate", s.ctx(_items(3), 1)),
        ("three items, three replicates", s.ctx(_items(3), 3)),
        ("one item, five replicates", s.ctx(_items(1), 5)),
    ]


def _gen(s: ScenarioGeneratorSubject, ctx: DesignContext) -> list[PlannedRun]:
    g = s.make()
    g.validate_params(dict(ctx.params))
    out = g.generate(ctx)
    assert isinstance(out, list), f"returned a {type(out).__name__}, not a list"
    return out


def _rows(out: list[PlannedRun]) -> list[tuple]:
    return [(r.scenario_id, r.item.get("id"), r.run_idx) for r in out]


def _refused(exc: Exception) -> bool:
    return isinstance(exc, ValueError)


@invariant("SG-01", "Every run names a scenario and an item of the experiment and a replicate in range.")
def _well_formed(s: ScenarioGeneratorSubject) -> None:
    for label, ctx in _cases(s):
        out = _gen(s, ctx)
        for r in out:
            assert isinstance(r, PlannedRun), f"{label}: {r!r} is not a PlannedRun"
            assert isinstance(r.scenario_id, str), f"{label}: a scenario id that is a {type(r.scenario_id).__name__}"
            assert r.scenario_id in ctx.scenario_ids, (
                f"{label}: scenario {r.scenario_id!r} is not one of {ctx.scenario_ids}"
            )
            assert any(r.item is it for it in ctx.dataset_items), (
                f"{label}: the item of {r.id!r} is not one the dataset holds"
            )
            assert isinstance(r.run_idx, int) and not isinstance(r.run_idx, bool), (
                f"{label}: run_idx {r.run_idx!r} is not an int"
            )
            assert 0 <= r.run_idx < ctx.n_runs, f"{label}: replicate {r.run_idx} is outside 0..{ctx.n_runs - 1}"


@invariant("SG-02", "No run is named twice: every run has its own id, the key of its result.")
def _unique(s: ScenarioGeneratorSubject) -> None:
    for label, ctx in _cases(s):
        ids = [r.id for r in _gen(s, ctx)]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        assert not dup, f"{label}: {len(dup)} run id(s) planned more than once, first {dup[0]!r}"


@invariant(
    "SG-03", "The same context gives the same plan, in the same order, from one instance called twice and from two."
)
def _deterministic(s: ScenarioGeneratorSubject) -> None:
    for label, ctx in _cases(s):
        used = s.generator()
        used.generate(ctx)
        first = _rows(used.generate(ctx))
        assert first == _rows(used.generate(ctx)), f"{label}: one instance planned the same context two ways"
        assert first == _rows(_gen(s, ctx)), f"{label}: two instances planned the same context two ways"


@invariant("SG-04", "The scenario ids, the items and the params it was given are not changed.")
def _inputs(s: ScenarioGeneratorSubject) -> None:
    for label, ctx in _cases(s):
        before = (list(ctx.scenario_ids), copy.deepcopy(ctx.dataset_items), ctx.n_runs, copy.deepcopy(ctx.params))
        _gen(s, ctx)
        after = (ctx.scenario_ids, ctx.dataset_items, ctx.n_runs, ctx.params)
        assert after == before, f"{label}: the context was changed"


@invariant(
    "SG-05",
    "Each scenario and item it plans gets every replicate, once: 0 to n_runs-1, and no run at all for no replicates.",
)
def _replicates(s: ScenarioGeneratorSubject) -> None:
    for label, ctx in _cases(s):
        groups: dict[tuple, list[int]] = defaultdict(list)
        for r in _gen(s, ctx):
            groups[(r.scenario_id, id(r.item))].append(r.run_idx)
        for (scenario, _), idx in groups.items():
            assert sorted(idx) == list(range(ctx.n_runs)), (
                f"{label}: scenario {scenario!r} got replicates {sorted(idx)}, not 0..{ctx.n_runs - 1}"
            )
    none = _gen(s, s.ctx(_items(3), 0))
    assert none == [], f"no replicates asked, {len(none)} run(s) planned"


@invariant("SG-06", "The scenarios and items planned do not depend on how many replicates are asked for.")
def _pairs_fixed(s: ScenarioGeneratorSubject) -> None:
    items = _items(3)
    seen = []
    for n in (1, 2, 4):
        seen.append({(r.scenario_id, r.item["id"]) for r in _gen(s, s.ctx(items, n))})
    assert seen[0] == seen[1] == seen[2], "the pairs planned changed with the number of replicates"
    assert seen[0], "nothing is planned for one replicate"


@invariant(
    "SG-07",
    "A design it cannot run is refused with a ValueError, before any run: unknown params, a scenario or an item that does not exist.",  # noqa: E501
)
def _refuses(s: ScenarioGeneratorSubject) -> None:
    g = s.make()
    try:
        g.validate_params({**s.params(list(s.scenario_ids), _items(3)), "__unknown__": 1})
    except ValueError:
        pass
    except Exception as exc:
        raise AssertionError(f"an unknown param raised {type(exc).__name__}, not ValueError") from exc
    else:
        raise AssertionError("an unknown param was accepted")
    for bad in s.bad_designs:
        try:
            g2 = s.make()
            g2.validate_params(copy.deepcopy(bad))
            out = g2.generate(DesignContext(list(s.scenario_ids), _items(3), 2, copy.deepcopy(bad)))
        except ValueError:
            continue
        except Exception as exc:
            raise AssertionError(f"design {bad} raised {type(exc).__name__}: {exc}, not ValueError") from exc
        raise AssertionError(f"design {bad} was run: {len(out)} run(s) planned")


@invariant("SG-08", "It declares an id and a default scheduler that is registered.")
def _declared(s: ScenarioGeneratorSubject) -> None:
    g = s.make()
    assert isinstance(getattr(g, "plugin_id", None), str) and g.plugin_id, "no plugin_id"
    default = getattr(g, "default_scheduler", None)
    assert isinstance(default, str), "no default_scheduler"
    known = set(get_registry().list_names("scheduler"))
    assert not default or default in known, (
        f"default_scheduler {default!r} is not a registered scheduler ({sorted(known)})"
    )
    if not default:
        raise NotChecked("no default scheduler: the host uses coverage")


@invariant("SG-09", "The plan holds exactly the (scenario, item) pairs the design asks for: none left out, none added.")
def _covers_the_design(s: ScenarioGeneratorSubject) -> None:
    g0 = s.make()
    oracle = s.expected or getattr(g0, "expected_pairs", None)
    if oracle is None:
        raise NotChecked(
            "the meaning of its design is not declared: give the subject `expected` or the plugin `expected_pairs(ctx)`"
        )  # noqa: E501
    for label, ctx in _cases(s):
        want = {(str(a), b) for a, b in oracle(ctx)}
        got = {(r.scenario_id, r.item.get("id")) for r in _gen(s, ctx)}
        assert got == want, (
            f"{label}: left out {sorted(map(str, want - got))[:3]}, added {sorted(map(str, got - want))[:3]}"
        )


@invariant(
    "SG-10",
    "The plan is no larger than scenarios x items x replicates, and the host refuses it, before any run, when it exceeds design.max_executions (and accepts it at the limit).",  # noqa: E501
)
def _size_bounded(s: ScenarioGeneratorSubject) -> None:
    from mas.lab.benchmark.execution import plan as host

    for label, ctx in _cases(s):
        out = _gen(s, ctx)
        cap = len(ctx.scenario_ids) * len(ctx.dataset_items) * ctx.n_runs
        assert len(out) <= cap, f"{label}: {len(out)} runs planned, more than the {cap} of the full product"
        if not out:
            continue
        g = s.generator(list(ctx.scenario_ids), ctx.dataset_items)
        real = host.resolve_scenario_generator
        host.resolve_scenario_generator = lambda _id, g=g: g
        try:
            design = {"plugin": "kit", "params": copy.deepcopy(ctx.params)}
            ok = host.build_execution_plan(
                list(ctx.scenario_ids), ctx.dataset_items, ctx.n_runs, design={**design, "max_executions": len(out)}
            )
            assert len(ok) == len(out), f"{label}: the host plan has {len(ok)} runs, the generator planned {len(out)}"
            try:
                host.build_execution_plan(
                    list(ctx.scenario_ids),
                    ctx.dataset_items,
                    ctx.n_runs,
                    design={**design, "max_executions": len(out) - 1},
                )
            except RuntimeError:
                pass
            else:
                raise AssertionError(f"{label}: a plan of {len(out)} runs passed max_executions={len(out) - 1}")
        finally:
            host.resolve_scenario_generator = real


def run_invariants(subject: ScenarioGeneratorSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class ScenarioGeneratorConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``design`` if it needs params), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    design: Design | None = None
    scenario_ids: tuple[str, ...] = ("s0", "s1", "s2", "s3")
    bad_designs: list[dict] = []
    expected: Callable[[DesignContext], set[tuple[str, Any]]] | None = None

    def _subject(self) -> ScenarioGeneratorSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return ScenarioGeneratorSubject(
            self.plugin_class,
            self.plugin_name or self.plugin_class.__name__,
            type(self).__dict__.get("design"),
            tuple(self.scenario_ids),
            list(self.bad_designs),
            type(self).__dict__.get("expected"),
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc


# ---- the registered generators, each with the design that makes it generate -----------------------------------------


def _all_pairs(ctx: DesignContext) -> set:
    return {(s, i["id"]) for s in ctx.scenario_ids for i in ctx.dataset_items}


def _coupled_pairs(ctx: DesignContext) -> set:
    out = set()
    for c in ctx.params["couplings"]:
        ids = c.get("items")
        out |= {(c["scenario"], i["id"]) for i in ctx.dataset_items if ids is None or i["id"] in ids}
    return out


def _factorial_pairs(ctx: DesignContext) -> set:
    drop = set(ctx.params.get("exclude") or [])
    return {(s, i["id"]) for s in ctx.scenario_ids if s not in drop for i in ctx.dataset_items}


def _one_factor_pairs(ctx: DesignContext) -> set:
    vary = ctx.params["vary"]
    pin_items = ctx.params.get("pin_items")
    items = [i["id"] for i in ctx.dataset_items if pin_items is None or i["id"] in pin_items]
    if vary["axis"] == "scenario":
        return {(s, i) for s in vary["values"] for i in items}
    scenarios = ctx.params.get("pin_scenarios") or ctx.scenario_ids
    return {(s, i) for s in scenarios for i in vary["values"]}


REGISTERED = {
    "cartesian": {"expected": _all_pairs},
    "coupled": {
        "expected": _coupled_pairs,
        "design": lambda sids, items: {
            "couplings": [{"scenario": sids[0], "items": [items[0]["id"]]}, {"scenario": sids[-1]}]
        },
        "bad_designs": [
            {"couplings": [{"scenario": "s0", "items": ["nope"]}]},
            {"couplings": [{"items": ["i0"]}]},
        ],
        "malformed": [{"couplings": 5}, {"couplings": ["s0"]}, {"couplings": [{"scenario": "s0", "items": 7}]}],
    },
    "factorial": {
        "expected": _factorial_pairs,
        "scenario_ids": ("gpt-0", "gpt-1", "claude-0", "claude-1"),
        "design": lambda sids, items: {
            "factors": {"model": ["gpt", "claude"], "temp": ["0", "1"]},
            "exclude": ["claude-1"],
        },
        "bad_designs": [
            {"factors": {"model": ["gpt", "zzz"], "temp": ["0"]}},
            {"factors": {"model": "gpt"}},
            {"factors": {}},
            {"factors": {"model": ["gpt"], "temp": ["0"]}, "exclude": "gpt-0"},
            {"factors": {"model": ["gpt"], "temp": ["0"]}, "exclude": [5]},
        ],
        "malformed": [{"factors": {"model": ["gpt"]}, "exclude": 5}, {"factors": [1]}],
    },
    "one_factor": {
        "expected": _one_factor_pairs,
        "design": lambda sids, items: {"vary": {"axis": "scenario", "values": sids[:2]}, "pin_items": [items[0]["id"]]},
        "bad_designs": [
            {"vary": {"axis": "scenario", "values": ["nope"]}},
            {"vary": {"axis": "item", "values": ["nope"]}},
            {"vary": {"axis": "colour", "values": ["s0"]}},
            {"vary": "scenario"},
            {"vary": {"axis": "scenario", "values": ["s0"]}, "pin_scenarios": ["nope"]},
        ],
        "malformed": [
            {"vary": {"axis": "item", "values": 5}},
            {"vary": {"axis": "scenario", "values": ["s0"]}, "pin_items": 3},
        ],
    },
}


def registered_subject(cls: type, plugin_name: str, *, malformed: bool = True, **over: Any) -> ScenarioGeneratorSubject:
    """The subject of a registered generator with its design; ``malformed`` adds the right-keys-wrong-types designs."""
    spec = {k: v for k, v in REGISTERED[plugin_name].items() if k != "malformed"}
    if malformed:
        spec["bad_designs"] = [*spec.get("bad_designs", []), *REGISTERED[plugin_name].get("malformed", [])]
    return ScenarioGeneratorSubject(lambda: cls(), plugin_name, **{**spec, **over})


def subject_for(cls: type, plugin_name: str, params: dict) -> ScenarioGeneratorSubject:
    """The subject certify-all runs for a registered generator (its design and every refused design, malformed too)."""
    return registered_subject(cls, plugin_name)
