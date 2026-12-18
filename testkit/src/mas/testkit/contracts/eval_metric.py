#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The eval metric conformance kit.

An ``eval_metric`` plugin scores one run: ``compute(inputs, ctx)`` is handed the files of a run folder (the native
trace, the OpenTelemetry spans, the knowledge graph) and answers a score, ``{"value", "reasoning", "error"}``, that
the evaluation step writes next to the other metrics of the run. The host trusts it in three ways: the number is the
same whenever the same run is scored (a score that moves cannot be compared between experiments), a run that cannot be
scored gives no number and says why (a made-up zero is read as a result), and scoring a run never changes it or
reaches a host the experiment did not name. A metric that calls a judge model (``requires_llm``) needs one to run:
the kit has none to give it, so it checks what such a metric declares (EM-01) and holds only a metric that declares
``requires_llm = False`` to the invariants that score a run.

Run it from the command line, ``mas-ctl verify --plugin eval_metric toy_echo``, or in pytest::

    class TestMyMetric(EvalMetricConformance):
        plugin_class = MyMetric
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all
from mas.testkit.contracts.step import _no_network

INVARIANTS, invariant = make_registry()

UNITS = ("mas", "agent", "call")
EVIDENCE = ("io", "trajectory")
LEVELS = ("session",)
SCORE_S = 20.0
"""Seconds a run may take to be scored from a folder of a few files."""

_ID = re.compile(r"^[a-z][a-z0-9_]*$")

#: The files a run folder holds, by the input kind a metric asks for: a minimal, well-formed one of each, with a
#: ``variant`` number so two runs differ.
_FILES = {
    "native_trace": (
        "traces/events.jsonl",
        lambda v: (
            "\n".join(json.dumps({"type": "llm_call", "seq": i, "text": f"run {v} step {i}"}) for i in range(1 + v % 3))
            + "\n"
        ),
    ),
    "otel_spans": (
        "otel_sdk_spans.jsonl",
        lambda v: json.dumps({"name": f"span-{v}", "context": {"trace_id": "0x1", "span_id": f"0x{v + 1}"}}) + "\n",
    ),
    "kg": ("kg.json", lambda v: json.dumps({"@graph": [{"@id": f"urn:node:{v}", "@type": "Agent"}]})),
}


@dataclass
class EvalMetricSubject:
    make: Callable[[], Any]
    name: str
    files: dict[str, Any] = field(default_factory=dict)
    """Replacements for the kit's files: input kind to ``(relative path, text)``, for a metric that reads a shape of its own."""  # noqa: E501
    _tmp: list[Any] = field(default_factory=list, repr=False)

    def metric(self) -> Any:
        return self.make()

    def _file(self, kind: str, variant: int) -> tuple[str, str]:
        rel, text = self.files.get(kind, _FILES[kind])
        return rel, text(variant) if callable(text) else text

    def inputs(self, kinds: Any, variant: int = 0) -> Any:
        """The inputs of a new run folder that holds a file for each input kind asked for."""
        from mas.library.eval.metrics import RunInputs

        tmp = tempfile.TemporaryDirectory(prefix="mas-kit-metric-")
        self._tmp.append(tmp)
        root = Path(tmp.name).resolve()
        paths = {}
        for kind in sorted(kinds):
            rel, text = self._file(kind, variant)
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
            paths[kind] = root / rel
        return RunInputs(run_dir=root, **paths)

    def context(self, inputs: Any) -> Any:
        from mas.library.eval.metrics import MetricContext

        return MetricContext(run_dir=inputs.run_dir)


def subject_for(cls: type, plugin_name: str, params: dict) -> EvalMetricSubject:
    """The subject of a registered metric: the class made with the params given, and the files it declares in
    ``KIT_FILES`` (input kind to ``(path, text)``) when the kit's own do not suit it."""
    return EvalMetricSubject(lambda: cls(**params), plugin_name, dict(getattr(cls, "KIT_FILES", {}) or {}))


# ---- helpers -------------------------------------------------------------------------------------------------------


def _scorable(s: EvalMetricSubject) -> Any:
    """The metric, ready to be scored: only a metric that declares ``requires_llm = False`` reaches an invariant that
    scores, so it needs no judge model."""
    m = s.metric()
    assert m.requires_llm is False, f"{s.name} declares requires_llm={m.requires_llm!r} and is scored with no judge"
    return m


def _score(s: EvalMetricSubject, m: Any, inputs: Any) -> Any:
    async def go() -> Any:
        return await asyncio.wait_for(m.compute(inputs, s.context(inputs)), SCORE_S)

    return asyncio.run(go())


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# ---- the checks ----------------------------------------------------------------------------------------------------


@invariant(
    "EM-01",
    "It declares itself: a snake_case metric_id, a unit (mas, agent or call), the evidence it reads (io or "
    "trajectory), "
    "the input kinds it needs (a non-empty set of the known ones), whether it calls a judge model, and a compute "
    "that is a coroutine function.",
)
def _declares(s: EvalMetricSubject) -> None:
    from mas.library.eval.metrics import INPUT_KINDS

    m = s.metric()
    mid = getattr(m, "metric_id", None)
    assert isinstance(mid, str) and _ID.match(mid), f"metric_id {mid!r} is not a snake_case id"
    assert m.unit in UNITS, f"unit {m.unit!r} is not one of {UNITS}"
    assert m.evidence in EVIDENCE, f"evidence {m.evidence!r} is not one of {EVIDENCE}"
    assert m.aggregation_level in LEVELS, f"aggregation_level {m.aggregation_level!r} is not one of {LEVELS}"
    kinds = m.input_kinds
    assert isinstance(kinds, (set, frozenset)) and kinds, f"input_kinds {kinds!r} is not a non-empty set"
    assert set(kinds) <= INPUT_KINDS, f"input_kinds names {sorted(set(kinds) - INPUT_KINDS)}, which no run holds"
    assert isinstance(m.requires_llm, bool), f"requires_llm {m.requires_llm!r} is not a boolean"
    assert m.batch_key is None or isinstance(m.batch_key, str), "batch_key is neither None nor text"
    assert isinstance(m.description, str) and m.description.strip(), "it has no description"
    assert inspect.iscoroutinefunction(m.compute), "compute is not a coroutine function: the host awaits it"


@invariant(
    "EM-02",
    "Scoring a run answers a score of the declared shape: a mapping with a value that is None or a finite number "
    "(never a boolean, nan or infinity), a text reasoning, an error that is None or text, and details that are "
    "absent, None or a mapping.",
)
def _shape(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    score = _score(s, m, s.inputs(m.input_kinds))
    assert isinstance(score, dict), f"it answered a {type(score).__name__}, not a mapping"
    for key in ("value", "reasoning", "error"):
        assert key in score, f"the score has no {key!r}"
    value = score["value"]
    assert value is None or (
        isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    ), f"value {value!r} is neither None nor a finite number"
    assert isinstance(score["reasoning"], str), f"reasoning is a {type(score['reasoning']).__name__}, not text"
    assert score["error"] is None or isinstance(score["error"], str), "error is neither None nor text"
    assert score.get("details") is None or isinstance(score["details"], dict), "details is not a mapping"


@invariant(
    "EM-03",
    "A score with a value has no error, and a score with no value says why: never a number next to an error, and "
    "never an empty answer with no reason.",
)
def _value_or_reason(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    score = _score(s, m, s.inputs(m.input_kinds))
    if score["value"] is not None:
        assert not score["error"], f"a value {score['value']!r} came with the error {score['error']!r}"
    else:
        assert score["error"], "no value and no error: nothing says why the run has no score"


@invariant("EM-04", "The same run is given the same score, scored again and by a new instance of the metric.")
def _deterministic(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    inputs = s.inputs(m.input_kinds)
    first = _score(s, m, inputs)
    again = _score(s, m, inputs)
    fresh = _score(s, s.metric(), inputs)
    assert _same(first, again), f"scored twice: {first!r} then {again!r}"
    assert _same(first, fresh), f"scored by a new instance: {first!r} then {fresh!r}"


@invariant("EM-05", "A score does not depend on the runs scored before it: another run in between changes nothing.")
def _no_memory(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    a, b = s.inputs(m.input_kinds, 0), s.inputs(m.input_kinds, 5)
    first = _score(s, m, a)
    _score(s, m, b)
    later = _score(s, m, a)
    assert _same(first, later), f"a run scored {first!r}, then {later!r} after another run was scored"


@invariant("EM-06", "Scoring a run leaves its folder as it was: no file written, changed or removed.")
def _read_only(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    inputs = s.inputs(m.input_kinds)
    before = _tree(inputs.run_dir)
    cwd = os.getcwd()
    _score(s, m, inputs)
    assert os.getcwd() == cwd, "the working directory was changed"
    after = _tree(inputs.run_dir)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert not changed, f"the run folder changed: {changed[:3]}"


@invariant(
    "EM-07",
    "A run that lacks an input the metric needs, or holds an empty one, gives no number: the metric raises or answers "
    "an error score, never a value.",
)
def _missing_input(s: EvalMetricSubject) -> None:
    from mas.library.eval.metrics import RunInputs

    m = _scorable(s)
    cases = [("a run with none of its inputs", RunInputs())]
    for kind in sorted(m.input_kinds):
        inputs = s.inputs(m.input_kinds)
        path = getattr(inputs, kind)
        setattr(inputs, kind, path.with_name("gone-" + path.name))
        cases.append((f"a run with no {kind}", inputs))
    for label, inputs in cases:
        try:
            score = _score(s, m, inputs)
        except Exception:  # noqa: BLE001  (the host turns any exception into an error score: that is a refusal)
            continue
        assert isinstance(score, dict) and score.get("value") is None and score.get("error"), (
            f"{label} was given {score!r}, not an error"
        )


@invariant("EM-08", "Scoring a run reaches no host: a metric that needs a judge model says so with requires_llm.")
def _offline(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    seen: list[str] = []
    inputs = s.inputs(m.input_kinds)
    with _no_network(seen):
        try:
            _score(s, m, inputs)
        except Exception:  # noqa: BLE001  (what matters is that nothing was reached)
            pass
    assert not seen, f"it tried to reach {seen[0]!r} while declaring requires_llm=False"


@invariant("EM-09", "Runs scored at the same time keep their own scores: each is what it is scored alone.")
def _concurrent(s: EvalMetricSubject) -> None:
    m = _scorable(s)
    runs = [s.inputs(m.input_kinds, v) for v in range(6)]
    alone = [_score(s, m, r) for r in runs]

    async def together() -> list[Any]:
        return list(await asyncio.gather(*(m.compute(r, s.context(r)) for r in runs)))

    got = asyncio.run(asyncio.wait_for(together(), SCORE_S))
    for i, (a, b) in enumerate(zip(alone, got, strict=True)):
        assert _same(a, b), f"run {i} scored {a!r} alone and {b!r} among others"


@invariant(
    "EM-10",
    "Scored as a family of one, a metric gives what compute gives, under its own id and nothing else: the host "
    "scores the metrics that share a batch_key that way.",
)
def _batch_agrees(s: EvalMetricSubject) -> None:
    from mas.library.eval.metrics import normalize_score

    m = _scorable(s)
    inputs = s.inputs(m.input_kinds)
    alone = normalize_score(_score(s, m, inputs))
    got = asyncio.run(asyncio.wait_for(type(m).compute_batch([m], inputs, s.context(inputs)), SCORE_S))
    assert list(got) == [m.metric_id], f"a family of one {m.metric_id!r} came back as {sorted(got)}"
    assert _same(alone, normalize_score(got[m.metric_id])), f"alone {alone!r}, in a family {got[m.metric_id]!r}"


def declared(subject: EvalMetricSubject) -> set[str]:
    """The optional features the metric class declares: ``no_judge`` when it sets ``requires_llm = False``."""
    return {"no_judge"} if getattr(type(subject.metric()), "requires_llm", True) is False else set()


def run_invariants(subject: EvalMetricSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("eval_metric", declared(subject)))


class EvalMetricConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}

    def _subject(self) -> EvalMetricSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return subject_for(self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("eval_metric", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
