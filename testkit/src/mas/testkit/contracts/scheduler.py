#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The scheduler conformance kit.

A scheduler orders the runs an experiment planned: ``order(runs, ctx)`` gets the runs the generator produced and
returns them in the order the host starts them. It runs in the lab, outside any agent, but the host trusts it with
the whole experiment: a run it drops is never run, a run it repeats runs twice, a run it invents has no result row,
and an order that changes between two calls makes a resumed experiment run a different plan.

Run it from the command line, ``mas-ctl verify --plugin scheduler coverage``, or in pytest::

    class TestMyScheduler(SchedulerConformance):
        plugin_class = MyScheduler
"""

from __future__ import annotations

import copy
import random
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import PlannedRun, ScheduleContext
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class SchedulerSubject:
    make: Callable[[], Any]
    name: str
    time_limit: float = 5.0  # seconds a scheduler has to order a very large plan

    def scheduler(self) -> Any:
        """A fresh scheduler, configured with no params."""
        return self.make()


def _items(n: int) -> list[dict]:
    return [{"id": f"i{k}", "question": f"q{k}", "nested": {"k": [k, None]}} for k in range(n)]


def _grid(scenarios: list[str], items: list[dict], n_runs: int) -> list[PlannedRun]:
    return [PlannedRun(s, it, r) for s in scenarios for it in items for r in range(n_runs)]


def _cases() -> list[tuple[str, list[PlannedRun], ScheduleContext]]:
    """Run sets a scheduler is given: empty, one run, a grid, shuffled, scenarios the context does not list."""
    scen = ["alpha", "beta", "gamma"]
    items = _items(3)
    grid = _grid(scen, items, 3)
    shuffled = list(grid)
    random.Random(7).shuffle(shuffled)
    twin = [{"id": "same", "v": 1}, {"id": "same", "v": 1}]  # equal by value, two objects
    noid = [{"question": "no id"}, {"question": "other"}]
    ctx = ScheduleContext(scenario_ids=scen)
    return [
        ("empty", [], ctx),
        ("one run", [PlannedRun("alpha", items[0], 0)], ctx),
        ("grid", grid, ctx),
        ("shuffled grid", shuffled, ctx),
        ("reversed grid", grid[::-1], ctx),
        ("context lists no scenario", shuffled, ScheduleContext()),
        ("context lists other scenarios", shuffled, ScheduleContext(scenario_ids=["zzz", "beta"])),
        ("one item shared by every scenario", _grid(scen, items[:1], 2), ctx),
        ("two equal items that are two objects", _grid(["alpha", "beta"], twin, 2), ScheduleContext(scenario_ids=scen)),
        ("items without an id", _grid(["alpha"], noid, 2), ScheduleContext(scenario_ids=["alpha"])),
        ("a run listed twice", [grid[0], grid[1], grid[0]], ctx),
        ("one parallel scenario", shuffled, ScheduleContext(scenario_ids=scen, parallel_scenarios=1)),
        ("a huge parallelism", shuffled, ScheduleContext(scenario_ids=scen, parallel_scenarios=10**6)),
        ("a zero parallelism", shuffled, ScheduleContext(scenario_ids=scen, parallel_scenarios=0)),
        (
            "unicode scenario ids",
            _grid(["é", "日本", "a b"], items[:2], 2),
            ScheduleContext(scenario_ids=["日本", "é"]),
        ),
    ]


def _key(run: Any) -> tuple[Any, Any, Any]:
    return (run.scenario_id, id(run.item), run.run_idx)


def _same_runs(out: Any, runs: list[PlannedRun]) -> str:
    """Why *out* is not the runs given (as a multiset of runs), or an empty string."""
    if not isinstance(out, list):
        return f"returned a {type(out).__name__}, not a list"
    if not all(isinstance(r, PlannedRun) for r in out):
        return "returned something that is not a PlannedRun"
    want, got = Counter(map(_key, runs)), Counter(map(_key, out))
    if got == want:
        return ""
    lost, extra = want - got, got - want
    parts = []
    if lost:
        parts.append(f"dropped {sum(lost.values())} run(s) (first: {_show(next(iter(lost)))})")
    if extra:
        parts.append(f"added or repeated {sum(extra.values())} run(s) (first: {_show(next(iter(extra)))})")
    return " and ".join(parts)


def _show(key: tuple) -> str:
    return f"scenario {key[0]!r} replicate {key[2]}"


def _ids(out: list[PlannedRun]) -> list[tuple]:
    return [_key(r) for r in out]


@invariant("SC-01", "The runs come back as they came in: none dropped, none repeated, none invented.")
def _permutation(s: SchedulerSubject) -> None:
    for label, runs, ctx in _cases():
        out = s.scheduler().order(list(runs), ctx)
        why = _same_runs(out, runs)
        assert not why, f"{label}: {why}"


@invariant(
    "SC-02", "The same runs and context give the same order, from one instance called twice and from two instances."
)
def _deterministic(s: SchedulerSubject) -> None:
    used = s.scheduler()
    for label, runs, ctx in _cases():
        first = _ids(used.order(list(runs), ctx))
        again = _ids(used.order(list(runs), ctx))
        fresh = _ids(s.scheduler().order(list(runs), ctx))
        assert first == again, f"{label}: one instance ordered the same runs two ways"
        assert first == fresh, f"{label}: two instances ordered the same runs two ways"


@invariant(
    "SC-03",
    "The runs it was given are not changed: the list keeps its order, the answer is a new list, items are untouched.",
)
def _inputs(s: SchedulerSubject) -> None:
    for label, runs, ctx in _cases():
        given = list(runs)
        before_items = copy.deepcopy([r.item for r in runs])
        before_ctx = copy.deepcopy(ctx)
        out = s.scheduler().order(given, ctx)
        assert [_key(r) for r in given] == [_key(r) for r in runs], (
            f"{label}: the list it was given was reordered or changed"
        )
        assert out is not given, (
            f"{label}: it returned the list it was given, so a caller that sorts the answer sorts the plan"
        )
        assert [r.item for r in runs] == before_items, f"{label}: an item was changed"
        assert ctx == before_ctx, f"{label}: the context was changed"
        out.append(PlannedRun("zz", {}, 0))
        assert [_key(r) for r in given] == [_key(r) for r in runs], (
            f"{label}: the answer shares its list with the input"
        )


@invariant("SC-04", "Odd contexts do not stop it: scenarios the context does not list, no scenarios, any parallelism.")
def _total(s: SchedulerSubject) -> None:
    for label, runs, ctx in _cases():
        try:
            out = s.scheduler().order(list(runs), ctx)
        except Exception as exc:
            raise AssertionError(f"{label}: raised {type(exc).__name__}: {exc}") from exc
        why = _same_runs(out, runs)
        assert not why, f"{label}: {why}"


@invariant("SC-05", "What it was given before does not change its order: a used instance orders like a new one.")
def _stateless(s: SchedulerSubject) -> None:
    cases = _cases()
    for label, runs, ctx in cases:
        want = _ids(s.scheduler().order(list(runs), ctx))
        used = s.scheduler()
        for _, other, other_ctx in cases:
            used.order(list(other), other_ctx)
        assert _ids(used.order(list(runs), ctx)) == want, (
            f"{label}: an instance that ordered other runs first ordered these differently"
        )


@invariant("SC-06", "Params it does not take are refused with a ValueError when it is configured, not ignored.")
def _params(s: SchedulerSubject) -> None:
    p = s.scheduler()
    assert hasattr(p, "validate_params"), "it has no validate_params, which every scheduler has"
    for bad in ({"__unknown__": 1}, {"order": "reverse", "__x": None}):
        try:
            p.validate_params(bad)
        except ValueError:
            continue
        except Exception as exc:
            raise AssertionError(f"{bad} raised {type(exc).__name__}, not ValueError") from exc
        raise AssertionError(f"{bad} was accepted")


def _replicates_ascending(runs: list[PlannedRun]) -> list[PlannedRun]:
    """The same runs with the replicates of each run in ascending order, in the slots the run's replicates held."""
    groups: dict[tuple, list[PlannedRun]] = {}
    for run in runs:
        groups.setdefault((run.scenario_id, id(run.item)), []).append(run)
    queues = {k: iter(sorted(v, key=lambda r: r.run_idx)) for k, v in groups.items()}
    return [next(queues[(r.scenario_id, id(r.item))]) for r in runs]


@invariant(
    "SC-07",
    "The replicates of one run stay in ascending order: given a plan whose replicates are in order, so is the answer.",
)
def _replicate_order(s: SchedulerSubject) -> None:
    for label, runs, ctx in _cases():
        given = _replicates_ascending(runs)
        out = s.scheduler().order(list(given), ctx)
        last: dict[tuple, int] = {}
        for r in out:
            key = (r.scenario_id, id(r.item))
            assert r.run_idx >= last.get(key, r.run_idx), (
                f"{label}: replicate {r.run_idx} of scenario {r.scenario_id!r} comes after replicate {last[key]}"
            )
            last[key] = r.run_idx


@invariant(
    "SC-08",
    "The parallelism hint is advice: unless the scheduler declares `uses_parallel_scenarios`, "
    "the order is the same for every hint.",
)
def _parallelism_is_advice(s: SchedulerSubject) -> None:
    scen = ["alpha", "beta", "gamma"]
    runs = _grid(scen, _items(4), 3)
    random.Random(11).shuffle(runs)
    seen = {
        hint: _ids(s.scheduler().order(list(runs), ScheduleContext(scenario_ids=scen, parallel_scenarios=hint)))
        for hint in (0, 1, 2, 3, 4, 7, 10**6)
    }
    base = seen[4]
    for hint, got in seen.items():
        assert got == base, f"the order with parallel_scenarios={hint} differs from the one with 4, undeclared"


@invariant(
    "SC-09", "A very large plan is ordered in bounded time, so a run never waits on an ordering that does not end."
)
def _terminates(s: SchedulerSubject) -> None:
    scen = [f"s{k}" for k in range(20)]
    runs = _grid(scen, _items(500), 2)  # 20000 runs
    random.Random(5).shuffle(runs)
    ctx = ScheduleContext(scenario_ids=scen)
    box: dict[str, Any] = {}

    def work() -> None:
        started = time.monotonic()
        try:
            box["out"] = s.scheduler().order(list(runs), ctx)
        except Exception as exc:  # noqa: BLE001  (reported below)
            box["error"] = exc
        box["seconds"] = time.monotonic() - started

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(s.time_limit)
    assert not thread.is_alive(), f"ordering {len(runs)} runs took more than {s.time_limit} s"
    assert "error" not in box, f"raised {type(box['error']).__name__}: {box['error']}"
    why = _same_runs(box["out"], runs)
    assert not why, why


def declared(subject: SchedulerSubject) -> set[str]:
    """The optional features the plugin declares: ``parallelism_advice`` unless ``uses_parallel_scenarios`` is True."""
    shaped = getattr(subject.scheduler(), "uses_parallel_scenarios", False)
    return set() if shaped is True else {"parallelism_advice"}


def run_invariants(subject: SchedulerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("scheduler", declared(subject)))


class SchedulerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> SchedulerSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return SchedulerSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("scheduler", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
