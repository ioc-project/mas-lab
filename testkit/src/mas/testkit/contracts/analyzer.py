#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The analyzer conformance kit.

An analyzer reads a results tree and writes a report: ``analyze(ctx)`` gets where the results are, the runs that were
planned and the folder names of the scenarios, and returns the report as a dict. It never runs a run, and any process
that has the merged tree may run it, so the report is a function of the tree and the plan, not of the machine, the
working directory or what the instance analyzed before. A results tree is what jobs on other machines left behind, so
it may be empty, partial or damaged: that is data to report, not a reason to stop.

Run it from the command line, ``mas-ctl verify --plugin analyzer native``, or in pytest::

    class TestMyAnalyzer(AnalyzerConformance):
        plugin_class = MyAnalyzer
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import AnalysisContext, PlannedRun
from mas.lab.benchmark.execution.wire import run_run_dir
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class AnalyzerSubject:
    make: Callable[[], Any]
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    """Params the analyzer is configured with (``validate_params`` is called with them, as the host does)."""

    facts: dict[str, Any] | None = None
    """Where the report states what it counts, so the numbers can be checked against the tree: ``planned`` (the key of
    the number of planned runs), ``complete`` (of complete runs), ``incomplete`` (of the list of ids of runs that did
    not finish), ``by_scenario`` (``(key, planned_key, complete_key)`` of a table per scenario id). Any may be left
    out. ``None`` falls back on the analyzer's optional ``REPORT_FACTS`` class attribute; with neither, the analyzer
    declares nothing about what its report counts and AN-10 is not in its contract."""

    def report_facts(self) -> dict[str, Any] | None:
        return self.facts or getattr(self.make(), "REPORT_FACTS", None)

    def analyzer(self) -> Any:
        p = self.make()
        p.validate_params(dict(self.params))
        return p


def _runs() -> list[PlannedRun]:
    items = [{"id": "i0", "q": {"k": [1, None]}}, {"id": "i1", "q": "é日本"}]
    return [PlannedRun(s, it, r) for s in ("alpha", "beta") for it in items for r in range(2)]


# What each of the eight runs left behind: a status and an error, ``None`` for nothing, or raw text for a damaged file.
_ALL_OK = [("ok", "")] * 8
_NONE: list[Any] = [None] * 8
_MIXED: list[Any] = [
    ("ok", ""),
    ("error", "boom"),
    None,
    ("cached", ""),
    ("error", ""),
    ("ok", ""),
    None,
    ("weird", "x"),
]
_HALF: list[Any] = [("ok", ""), ("ok", ""), ("ok", ""), ("ok", ""), None, None, None, None]
_DAMAGED: list[Any] = [
    "{not json",
    "[]",
    "",
    '{"status": ',
    "null",
    ("ok", ""),
    '"just text"',
    '{"status": {"nested": 1}, "error": [1], "attempts": "many"}',
]


def _write(root: Path, runs: list[PlannedRun], states: list[Any], dir_names: dict[str, str]) -> None:
    for run, state in zip(runs, states, strict=True):
        if state is None:
            continue
        folder = run_run_dir(root, run, dir_names)
        folder.mkdir(parents=True, exist_ok=True)
        if isinstance(state, str):
            (folder / "result.json").write_text(state, encoding="utf-8")
        else:
            (folder / "result.json").write_text(
                json.dumps({"status": state[0], "error": state[1], "attempts": 1}), encoding="utf-8"
            )
        (folder / "trace.jsonl").write_text('{"event": 1}\n', encoding="utf-8")


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class _Tree:
    """A results tree in a temporary directory, beside a bystander file, and a working directory of its own."""

    def __init__(
        self, states: list[Any], dir_names: dict[str, str] | None = None, runs: list[PlannedRun] | None = None
    ) -> None:
        self.runs = runs if runs is not None else _runs()
        self.dir_names = dir_names or {}
        self.states = states
        self.tmp = tempfile.TemporaryDirectory(prefix="mas-kit-analyzer-")
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "results"
        self.cwd = self.base / "cwd"
        self.cwd.mkdir()
        (self.base / "bystander.txt").write_text("not mine", encoding="utf-8")
        self.root.mkdir()
        _write(self.root, self.runs, states, self.dir_names)

    def ctx(self, params: dict | None = None) -> AnalysisContext:
        return AnalysisContext(self.root, list(self.runs), dict(self.dir_names), dict(params or {}))

    def run(self, analyzer: Any, params: dict | None = None) -> Any:
        before = os.getcwd()
        os.chdir(self.cwd)
        try:
            return analyzer.analyze(self.ctx(params))
        finally:
            os.chdir(before)

    def __enter__(self) -> _Tree:
        return self

    def __exit__(self, *exc: object) -> None:
        self.tmp.cleanup()


def _trees() -> list[tuple[str, Callable[[], _Tree]]]:
    names = {"alpha": "alpha-dir", "beta": "β beta"}
    return [
        ("no results at all", lambda: _Tree(_NONE)),
        ("every run complete", lambda: _Tree(_ALL_OK)),
        ("a mix of results", lambda: _Tree(_MIXED)),
        ("half the runs done", lambda: _Tree(_HALF)),
        ("damaged result files", lambda: _Tree(_DAMAGED)),
        ("scenario folders named differently", lambda: _Tree(_MIXED, names)),
        ("no run planned", lambda: _Tree([], runs=[])),
        ("one run planned", lambda: _Tree([("ok", "")], runs=_runs()[:1])),
    ]


@invariant("AN-01", "The report is a plain JSON object: it survives a round trip through JSON unchanged.")
def _json(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            report = tree.run(s.analyzer())
            assert isinstance(report, dict), f"{label}: returned a {type(report).__name__}, not a dict"
            try:
                again = json.loads(json.dumps(report))
            except (TypeError, ValueError) as exc:
                raise AssertionError(f"{label}: the report is not JSON: {exc}") from exc
            assert again == report, (
                f"{label}: the report changes in a round trip through JSON (keys that are not text, tuples, ...)"
            )


@invariant("AN-02", "An empty, partial or damaged tree is reported on, never an exception.")
def _total(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            try:
                tree.run(s.analyzer())
            except Exception as exc:
                raise AssertionError(f"{label}: raised {type(exc).__name__}: {exc}") from exc
    with _Tree(_NONE) as tree:
        tree.root = tree.base / "never" / "made"
        try:
            tree.run(s.analyzer())
        except Exception as exc:
            raise AssertionError(f"a results root that does not exist: raised {type(exc).__name__}: {exc}") from exc


@invariant(
    "AN-03",
    "The same tree gives the same report, from one instance called twice, from two, and from another working directory.",  # noqa: E501
)
def _deterministic(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            used = s.analyzer()
            first = tree.run(used)
            assert first == tree.run(used), f"{label}: one instance reported on one tree two ways"
            assert first == tree.run(s.analyzer()), f"{label}: two instances reported on one tree two ways"
            assert first == s.analyzer().analyze(tree.ctx()), f"{label}: the report depends on the working directory"


@invariant(
    "AN-04",
    "It never runs a run: it changes no file of a run's folder and creates none, not even for a run with no result.",
)
def _read_only(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            folders = [run_run_dir(tree.root, r, tree.dir_names) for r in tree.runs]
            before = {str(p): _files(p) for p in folders if p.exists()}
            tree.run(s.analyzer())
            for folder in folders:
                after = _files(folder) if folder.exists() else None
                was = before.get(str(folder))
                assert after == was, (
                    f"{label}: the folder of a run changed ({folder.name}): {'created' if was is None else 'edited'}"
                )


@invariant("AN-05", "The runs, items, folder names and params it was given are not changed.")
def _inputs(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            ctx = tree.ctx({"k": [1, {"z": None}]})
            before = (
                list(ctx.runs),
                copy.deepcopy([r.item for r in ctx.runs]),
                dict(ctx.dir_names),
                copy.deepcopy(ctx.params),
            )
            s.analyzer().analyze(ctx)
            after = (list(ctx.runs), [r.item for r in ctx.runs], dict(ctx.dir_names), ctx.params)
            assert after == before, f"{label}: the context was changed"


@invariant(
    "AN-06", "The report is about the tree: no results, some results and every result give three different reports."
)
def _depends(s: AnalyzerSubject) -> None:
    reports = []
    for states in (_NONE, _HALF, _ALL_OK):
        with _Tree(states) as tree:
            reports.append(json.dumps(tree.run(s.analyzer()), sort_keys=True, default=str))
    assert len(set(reports)) == 3, "trees with no, half and all results got the same report"


@invariant("AN-07", "What it analyzed before does not change a report: a used instance reports like a new one.")
def _stateless(s: AnalyzerSubject) -> None:
    used = s.analyzer()
    for _, build in _trees():
        with build() as tree:
            tree.run(used)
    for label, build in _trees():
        with build() as tree:
            want = tree.run(s.analyzer())
        with build() as tree:
            assert tree.run(used) == want, f"{label}: an instance that analyzed other trees first reported differently"


@invariant("AN-08", "It writes only inside the results root: nothing appears beside it or in the working directory.")
def _confined(s: AnalyzerSubject) -> None:
    for label, build in _trees():
        with build() as tree:
            outside = _files(tree.base)
            tree.run(s.analyzer())
            after = _files(tree.base)
            changed = sorted(
                k for k in set(outside) | set(after) if not k.startswith("results") and outside.get(k) != after.get(k)
            )
            assert not changed, f"{label}: it wrote outside the results root: {changed[:3]}"


@invariant("AN-09", "Params it does not take are refused with a ValueError when it is configured, not ignored.")
def _params(s: AnalyzerSubject) -> None:
    p = s.make()
    try:
        p.validate_params({**s.params, "__unknown__": 1})
    except ValueError:
        return
    except Exception as exc:
        raise AssertionError(f"an unknown param raised {type(exc).__name__}, not ValueError") from exc
    raise AssertionError("an unknown param was accepted")


def _finished(state: Any) -> bool:
    """A run is complete when it left a readable result whose status is ok or cached."""
    return isinstance(state, tuple) and state[0] in ("ok", "cached")


@invariant(
    "AN-10",
    "The numbers it reports are the tree's: the planned runs, the complete ones, the ids of those that did not finish (missing, failed or damaged) and the table per scenario match what the tree holds.",  # noqa: E501
)
def _report_correct(s: AnalyzerSubject) -> None:
    facts = s.report_facts()
    assert facts, "it declares REPORT_FACTS and they are empty"
    for label, build in _trees():
        with build() as tree:
            report = tree.run(s.analyzer())
            done = [_finished(st) for st in tree.states] if tree.states else []
            runs = tree.runs
            truth_ids = sorted(r.id for r, d in zip(runs, done, strict=False) if not d)
            if "planned" in facts:
                assert report.get(facts["planned"]) == len(runs), (
                    f"{label}: reports {report.get(facts['planned'])!r} planned runs, the plan has {len(runs)}"
                )
            if "complete" in facts:
                assert report.get(facts["complete"]) == sum(done), (
                    f"{label}: reports {report.get(facts['complete'])!r} complete runs, the tree has {sum(done)}"
                )
            if "incomplete" in facts:
                got = report.get(facts["incomplete"])
                assert isinstance(got, list) and sorted(got) == truth_ids, (
                    f"{label}: reports the unfinished runs {got!r}, the tree has {truth_ids}"
                )
            if "by_scenario" in facts:
                key, planned_key, complete_key = facts["by_scenario"]
                table = report.get(key)
                assert isinstance(table, dict), f"{label}: no table per scenario under {key!r}"
                for sid in {r.scenario_id for r in runs}:
                    mine = [d for r, d in zip(runs, done, strict=False) if r.scenario_id == sid]
                    n_planned = sum(1 for r in runs if r.scenario_id == sid)
                    row = table.get(sid) or {}
                    assert row.get(planned_key) == n_planned and row.get(complete_key) == sum(mine), (
                        f"{label}: scenario {sid!r}: reports {row}, the tree has planned {n_planned}, complete {sum(mine)}"  # noqa: E501
                    )
                assert set(table) == {r.scenario_id for r in runs}, f"{label}: the table names scenarios not planned"


def declared(subject: AnalyzerSubject) -> set[str]:
    """The optional features the analyzer declares: ``REPORT_FACTS``, where its report states what it counts."""
    return {"report_facts"} if subject.report_facts() is not None else set()


def run_invariants(subject: AnalyzerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("analyzer", declared(subject)))


class AnalyzerConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}
    facts: dict[str, Any] | None = None

    def _subject(self) -> AnalyzerSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return AnalyzerSubject(
            self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params), self.facts
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        why = Applies("analyzer", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
