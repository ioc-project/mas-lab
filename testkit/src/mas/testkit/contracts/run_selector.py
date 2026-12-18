#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The run selector conformance kit.

A run selector chooses which runs come next from a pool of planned runs: ``select(pool, ctx)`` gets the runs the host
hands over (the unfinished ones, or every planned run for a selector that ranks scenarios) and the scores of the
scenarios, and returns the runs to run. It is a pure function: the same pool, scores and params give the same runs.
A run it invents has no place in the plan, a run it repeats runs twice, a selector that guesses a score it was not
given ranks a scenario by chance, and a selector that answers nothing for a pool that has runs ends the experiment.

Run it from the command line, ``mas-ctl verify --plugin run_selector successive_halving``, or in pytest::

    class TestMySelector(RunSelectorConformance):
        plugin_class = MySelector

A selector declares, as class attributes, what it does beyond the common contract: ``RANKS_BY_SCORE = True`` (it
keeps the best-scoring scenarios and refuses a scenario with no score) and ``BUDGETS`` (how many scenarios its params
make it keep).
"""

from __future__ import annotations

import copy
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import PlannedRun, SelectContext
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class RunSelectorSubject:
    make: Callable[[], Any]
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    """Params the selector is configured with (``validate_params`` is called with them, as the host does)."""

    budgets: list[tuple[dict[str, Any], Callable[[int], int]]] = field(default_factory=list)
    """Declared budgets: (params, how many distinct scenarios it keeps out of n with distinct scores, as a function of
    n). Empty falls back on the plugin's optional ``BUDGETS`` class attribute, of the same shape."""

    def declared_budgets(self) -> list[tuple[dict[str, Any], Callable[[int], int]]]:
        return self.budgets or list(getattr(self.make(), "BUDGETS", ()))

    def selector(self) -> Any:
        p = self.make()
        p.validate_params(dict(self.params))
        return p

    def ctx(self, scores: dict[str, float]) -> SelectContext:
        return SelectContext(scores=dict(scores), params=dict(self.params))


def _pool(scenarios: list[str], n_items: int = 2, n_runs: int = 2) -> list[PlannedRun]:
    items = [{"id": f"i{k}", "q": [k, {"x": None}]} for k in range(n_items)]
    return [PlannedRun(s, it, r) for s in scenarios for it in items for r in range(n_runs)]


def _key(run: Any) -> tuple[Any, Any, Any]:
    return (run.scenario_id, id(run.item), run.run_idx)


def _cases() -> list[tuple[str, list[PlannedRun], dict[str, float]]]:
    names = ["s0", "s1", "s2", "s3", "s4", "s5"]
    pool = _pool(names)
    shuffled = list(pool)
    random.Random(3).shuffle(shuffled)
    distinct = {n: float(i) for i, n in enumerate(names)}
    return [
        ("distinct scores", pool, distinct),
        ("shuffled pool", shuffled, distinct),
        ("descending scores", pool, {n: -float(i) for i, n in enumerate(names)}),
        ("every scenario tied", pool, dict.fromkeys(names, 0.5)),
        ("negative, zero and huge scores", pool, dict(zip(names, [-1e9, -1.0, 0.0, 1e-9, 1.0, 1e12], strict=True))),
        ("one scenario", _pool(["only"]), {"only": 1.0}),
        ("two scenarios", _pool(["a", "b"], 1, 3), {"a": 2.0, "b": 1.0}),
        ("scores for scenarios not in the pool", _pool(["s2", "s4"]), {**distinct, "ghost": 99.0}),
        ("unicode scenario ids", _pool(["é", "日本", "a b"], 1, 1), {"é": 1.0, "日本": 2.0, "a b": 3.0}),
        ("a run of a scenario listed twice", [*pool, pool[0]][:7], distinct),
    ]


def _chosen(out: Any, label: str) -> list[PlannedRun]:
    assert isinstance(out, list), f"{label}: returned a {type(out).__name__}, not a list"
    assert all(isinstance(r, PlannedRun) for r in out), f"{label}: returned something that is not a PlannedRun"
    return out


@invariant("RS-01", "It answers runs of the pool only: none invented, none more times than the pool holds it.")
def _subset(s: RunSelectorSubject) -> None:
    for label, pool, scores in _cases():
        out = _chosen(s.selector().select(list(pool), s.ctx(scores)), label)
        extra = Counter(map(_key, out)) - Counter(map(_key, pool))
        assert not extra, (
            f"{label}: answered {sum(extra.values())} run(s) the pool does not hold (scenario {next(iter(extra))[0]!r})"
        )


@invariant("RS-02", "The same pool, scores and params give the same runs, from one instance called twice and from two.")
def _deterministic(s: RunSelectorSubject) -> None:
    used = s.selector()
    for label, pool, scores in _cases():
        first = [_key(r) for r in used.select(list(pool), s.ctx(scores))]
        again = [_key(r) for r in used.select(list(pool), s.ctx(scores))]
        fresh = [_key(r) for r in s.selector().select(list(pool), s.ctx(scores))]
        assert first == again, f"{label}: one instance chose differently from the same inputs"
        assert first == fresh, f"{label}: two instances chose differently from the same inputs"


@invariant("RS-03", "The pool, its items, the scores and the params it was given are not changed.")
def _inputs(s: RunSelectorSubject) -> None:
    for label, pool, scores in _cases():
        given = list(pool)
        items = copy.deepcopy([r.item for r in pool])
        ctx = s.ctx(scores)
        before = (copy.deepcopy(dict(ctx.scores)), copy.deepcopy(ctx.params))
        out = s.selector().select(given, ctx)
        assert [_key(r) for r in given] == [_key(r) for r in pool], f"{label}: the pool was reordered, grown or emptied"
        assert [r.item for r in pool] == items, f"{label}: an item was changed"
        assert (dict(ctx.scores), ctx.params) == before, f"{label}: the scores or the params were changed"
        if out is given:
            raise AssertionError(
                f"{label}: it returned the pool list itself, so a caller that edits the answer edits the pool"
            )


@invariant("RS-04", "An empty pool gives no runs, whatever the scores: nothing to choose is not an error.")
def _empty(s: RunSelectorSubject) -> None:
    for scores in ({}, {"a": 1.0}):
        try:
            out = s.selector().select([], s.ctx(scores))
        except Exception as exc:
            raise AssertionError(f"an empty pool raised {type(exc).__name__}: {exc}") from exc
        assert list(out) == [], f"an empty pool gave {len(out)} run(s)"


@invariant(
    "RS-05", "A pool that has runs gives at least one: a selector that answers nothing ends the experiment early."
)
def _progress(s: RunSelectorSubject) -> None:
    for label, pool, scores in _cases():
        out = _chosen(s.selector().select(list(pool), s.ctx(scores)), label)
        assert out, f"{label}: {len(pool)} run(s) in the pool and none chosen"


@invariant("RS-06", "A scenario with no score is refused with a ValueError, not given a guessed one.")
def _missing_score(s: RunSelectorSubject) -> None:
    _, pool, scores = _cases()[0]
    partial = {k: v for k, v in scores.items() if k != "s3"}
    try:
        out = s.selector().select(list(pool), s.ctx(partial))
    except ValueError:
        return
    except Exception as exc:
        raise AssertionError(f"a missing score raised {type(exc).__name__}, not ValueError") from exc
    raise AssertionError(f"a scenario with no score was ranked anyway ({len(out)} run(s) chosen)")


@invariant("RS-07", "The runs chosen do not depend on the order the pool arrives in.")
def _order_free(s: RunSelectorSubject) -> None:
    for label, pool, scores in _cases():
        want = Counter(_key(r) for r in s.selector().select(list(pool), s.ctx(scores)))
        for seed in (1, 2, 3):
            mixed = list(pool)
            random.Random(seed).shuffle(mixed)
            got = Counter(_key(r) for r in s.selector().select(mixed, s.ctx(scores)))
            assert got == want, f"{label}: a pool in another order gave other runs"


@invariant("RS-08", "A selector that ranks by score keeps the best-scoring scenario.")
def _keeps_best(s: RunSelectorSubject) -> None:
    for label, pool, scores in _cases():
        if len(set(scores.values())) != len(scores):
            continue
        present = {r.scenario_id for r in pool}
        best = max(present, key=lambda sid: scores[sid])
        out = s.selector().select(list(pool), s.ctx(scores))
        assert any(r.scenario_id == best for r in out), f"{label}: the best-scoring scenario {best!r} was dropped"


@invariant(
    "RS-09",
    "It declares what the host reads (an id, its pool, its param names, a DEFAULT flag that is a bool when present) and refuses unknown params.",  # noqa: E501
)
def _declared(s: RunSelectorSubject) -> None:
    p = s.selector()
    assert isinstance(getattr(p, "plugin_id", None), str) and p.plugin_id, "no plugin_id"
    assert getattr(p, "pool", None) in ("incomplete", "all"), (
        f"pool is {getattr(p, 'pool', None)!r}, not 'incomplete' or 'all'"
    )
    names = getattr(p, "PARAM_NAMES", None)
    assert isinstance(names, frozenset) and all(isinstance(n, str) for n in names), (
        "PARAM_NAMES is not a frozenset of names"
    )
    assert isinstance(getattr(p, "DEFAULT", False), bool), "DEFAULT is not a bool"
    bad = "__unknown__"
    assert bad not in names
    try:
        s.make().validate_params({**s.params, bad: 1})
    except ValueError:
        return
    except Exception as exc:
        raise AssertionError(f"an unknown param raised {type(exc).__name__}, not ValueError") from exc
    raise AssertionError("an unknown param was accepted")


@invariant(
    "RS-10",
    "A selector that declares a budget (a number or fraction of scenarios to keep, as a function of its params) keeps exactly that many scenarios, with all their runs.",  # noqa: E501
)
def _budget(s: RunSelectorSubject) -> None:
    budgets = s.declared_budgets()
    for params, keeps in budgets:
        for n in (1, 2, 3, 6, 7, 10):
            names = [f"s{k}" for k in range(n)]
            pool = _pool(names, 2, 2)
            scores = {m: float(k) for k, m in enumerate(names)}
            p = s.make()
            p.validate_params(dict(params))
            out = _chosen(p.select(list(pool), SelectContext(scores=dict(scores), params=dict(params))), f"{params}")
            kept = {r.scenario_id for r in out}
            want = keeps(n)
            assert len(kept) == want, f"params {params}, {n} scenario(s): kept {len(kept)} scenario(s), declared {want}"
            for sid in kept:
                held = sum(1 for r in pool if r.scenario_id == sid)
                got = sum(1 for r in out if r.scenario_id == sid)
                assert got == held, f"params {params}: scenario {sid!r} kept {got} of its {held} runs"


def declared(subject: RunSelectorSubject) -> set[str]:
    """The optional features the plugin declares: ``RANKS_BY_SCORE`` is True, and ``BUDGETS`` (or a budget the subject
    gives) is not empty."""
    out = set()
    if getattr(subject.make(), "RANKS_BY_SCORE", False) is True:
        out.add("ranks_by_score")
    if subject.declared_budgets():
        out.add("budget")
    return out


def run_invariants(subject: RunSelectorSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("run_selector", declared(subject)))


class RunSelectorConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}

    def _subject(self) -> RunSelectorSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return RunSelectorSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("run_selector", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
