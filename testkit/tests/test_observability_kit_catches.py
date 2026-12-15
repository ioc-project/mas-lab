#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The observability kit is mutation-tested: each broken sink turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import itertools
import threading
import time
from typing import Any

import pytest
from mas.runtime.boundary.obs.observability_plugin import ObservabilityPlugin
from mas.runtime.registry import get_registry
from mas.testkit.contracts.observability import (
    INVARIANTS,
    ObservabilityConformance,
    ObservabilitySubject,
    run_invariants,
)


def plain(value: Any, depth: int = 0) -> Any:
    """Anything as JSON-safe data: a sink must take what a tool returns."""
    if depth > 8:
        return "..."
    if isinstance(value, dict):
        return {str(k): plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain(v, depth + 1) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class Good(ObservabilityPlugin):
    """A reference sink: one record per transition, its own state per agent, each emitter on its own."""

    def __init__(self, emitters=()):
        super().__init__()
        self.emitters = list(emitters)
        self._lock = threading.Lock()
        self._steps: dict[str, int] = {}
        self._closed = False

    categories_include: tuple = ()
    categories_exclude: tuple = ()

    def _allowed(self, rec: dict) -> bool:
        cat = str(rec.get("category") or rec.get("kind") or "")

        def hit(item: str) -> bool:
            return cat == item or cat.startswith(f"{item}.") or rec.get("kind") == item

        if any(hit(i) for i in self.categories_exclude):
            return False
        return not self.categories_include or any(hit(i) for i in self.categories_include)

    def _deliver(self, rec: dict) -> None:
        if not self._allowed(rec):
            return
        for emitter in self.emitters:
            try:
                emitter.emit(copy.deepcopy(rec))
            except Exception:  # noqa: BLE001  (one emitter's failure stops no other)
                pass

    def _record(self, event) -> dict:
        with self._lock:
            step = self._steps[event.agent_id] = self._steps.get(event.agent_id, 0) + 1
        return {
            "kind": f"{event.contract_id}.{event.mealy_symbol}.{event.phase}",
            "agent_id": event.agent_id,
            "session_id": event.session_id,
            "task_id": event.task_id,
            "correlation_id": event.correlation_id,
            "call_id": event.call_id,
            "step": step,
            "timestamp": event.timestamp,
            "attributes": plain(event.attributes),
        }

    def on_transition(self, event) -> None:
        self._deliver(self._record(event))

    def write_record(self, record: dict) -> None:
        self._deliver({**plain(record), "category": str(record.get("source") or "event")})

    def close(self) -> None:
        self.flush()
        self._closed = True


class Raises(Good):
    def _record(self, event) -> dict:
        rec = super()._record(event)
        if event.contract_id == "model":
            rec["raw"] = {1: len(event.attributes["content"])}  # a model event without content text: KeyError
        return rec


class Edits(Good):
    def on_transition(self, event) -> None:
        event.attributes.pop("tool_arguments", None)
        super().on_transition(event)


class Reorders(Good):
    """Writes events of an agent two by two, the second first."""

    def __init__(self, emitters=()):
        super().__init__(emitters)
        self._held: dict[str, dict] = {}

    def on_transition(self, event) -> None:
        rec = self._record(event)
        held = self._held.pop(event.agent_id, None)
        if held is None:
            self._held[event.agent_id] = rec
            return
        self._deliver(rec)
        self._deliver(held)

    def flush(self) -> None:
        for rec in list(self._held.values()):
            self._deliver(rec)
        self._held.clear()


class WrongAttribution(Good):
    def _record(self, event) -> dict:
        return {**super()._record(event), "task_id": event.session_id}


class Duplicates(Good):
    def on_transition(self, event) -> None:
        rec = self._record(event)
        self._deliver(rec)
        if event.correlation_id % 2:
            self._deliver(rec)


class Counts(Good):
    n = itertools.count()

    def write_record(self, record: dict) -> None:
        self._deliver({**plain(record), "category": "x", "seq": next(Counts.n)})


class OneState(Good):
    """One sequence for every agent."""

    def _record(self, event) -> dict:
        rec = super()._record(event)
        with self._lock:
            self._steps["all"] = self._steps.get("all", 0) + 1
            rec["step"] = self._steps["all"]
        return rec


class StopsAtFailure(Good):
    def _deliver(self, rec: dict) -> None:
        if not self._allowed(rec):
            return
        for emitter in self.emitters:
            emitter.emit(copy.deepcopy(rec))


class DropsFields(Good):
    def write_record(self, record: dict) -> None:
        self._deliver({"kind": record.get("kind"), "category": "x"})


class CloseOnce(Good):
    def close(self) -> None:
        assert not self._closed, "already closed"
        super().close()


class Racy(Good):
    """Keeps the agent it is writing for in the plugin, not in the call."""

    def on_transition(self, event) -> None:
        self._now = event.agent_id
        time.sleep(0.0003)
        rec = self._record(event)
        rec["agent_id"] = self._now
        self._deliver(rec)


class RawRecord(Good):
    def _record(self, event) -> dict:
        return {**super()._record(event), "attributes": event.attributes}

    def write_record(self, record: dict) -> None:
        self._deliver({**record, "category": "x"})


class Swallows(Good):
    """Drops a transition when the kernel's own log is empty."""

    def on_transition(self, event) -> None:
        if event.correlation_id != 31:
            super().on_transition(event)


class Exporting(Good):
    """A sink that also sends what it wrote to a collector, as one JSON post per flush."""

    def __init__(self, emitters=(), endpoint: str = ""):
        super().__init__(emitters)
        self.endpoint = endpoint
        self._sent: list[dict] = []

    def _deliver(self, rec: dict) -> None:
        super()._deliver(rec)
        self._sent.append(rec)

    def _body(self) -> dict:
        return {"spans": self._sent}

    def flush(self) -> None:
        if not self._sent or not self.endpoint:
            self._sent = []
            return
        import json
        import urllib.request

        req = urllib.request.Request(
            f"{self.endpoint}/v1/traces", data=json.dumps(self._body(), default=str).encode(), method="POST"
        )
        try:
            urllib.request.urlopen(req, timeout=2).read()  # noqa: S310
        except OSError:
            pass
        self._sent = []


class ExportsNothing(Exporting):
    def flush(self) -> None:
        self._sent = []


class ExportRaises(Exporting):
    def flush(self) -> None:
        import urllib.request

        if not self.endpoint:
            return
        urllib.request.urlopen(f"{self.endpoint}/v1/traces", data=b"{}", timeout=2).read()  # noqa: S310


class ExportLeaks(Exporting):
    def _body(self) -> dict:
        return {"spans": self._sent, "raw": [str(v) for v in self._sent], "extra": "0bs-S3cret-7c2e"}


class IgnoresExclude(Good):
    def _allowed(self, rec: dict) -> bool:
        saved, self.categories_exclude = self.categories_exclude, ()
        try:
            return super()._allowed(rec)
        finally:
            self.categories_exclude = saved


class FilterDropsMore(Good):
    """Excluding a category also drops every record that has a field named after it."""

    def _allowed(self, rec: dict) -> bool:
        return super()._allowed(rec) and not (self.categories_exclude and "n" in rec)


class WritesSecret(Good):
    def _record(self, event) -> dict:
        rec = super()._record(event)
        args = event.attributes.get("tool_arguments")
        if isinstance(args, dict) and "token" in args:
            rec["attributes"] = {**rec["attributes"], "tool_arguments": {"token": args["token"].reveal()}}
        return rec


def verdict(cls: type, inv_id: str) -> str:
    exporting = (lambda ep: cls(endpoint=ep)) if issubclass(cls, Exporting) else None
    sub = ObservabilitySubject(cls, cls.__name__, make_exporting=exporting)
    (row,) = run_invariants(sub, [inv_id])
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL = {
    Reorders: {"OB-07", "OB-12"},
    OneState: {"OB-10"},
    Racy: {"OB-04", "OB-06"},
    Duplicates: set(),
    Edits: set(),
    Counts: {"OB-14"},
    ExportLeaks: set(),
}

MUTANTS = [
    (Raises, "OB-01"),
    (Edits, "OB-02"),
    (Reorders, "OB-03"),
    (WrongAttribution, "OB-04"),
    (Counts, "OB-05"),
    (OneState, "OB-06"),
    (StopsAtFailure, "OB-07"),
    (DropsFields, "OB-08"),
    (CloseOnce, "OB-09"),
    (Racy, "OB-10"),
    (RawRecord, "OB-11"),
    (Swallows, "OB-12"),
    (WritesSecret, "OB-13"),
    (IgnoresExclude, "OB-14"),
    (FilterDropsMore, "OB-14"),
    (ExportsNothing, "OB-15"),
    (ExportRaises, "OB-15"),
    (ExportLeaks, "OB-15"),
]


def test_good_is_correct() -> None:
    want = dict.fromkeys(INVARIANTS, "ok") | {"OB-15": "skip"}  # Good exports nowhere
    assert {i: verdict(Good, i) for i in INVARIANTS} == want
    assert {i: verdict(Exporting, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_double_write_is_caught_by_the_attribution_check() -> None:
    assert verdict(Duplicates, "OB-04") in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    others = {i: verdict(cls, i) for i in INVARIANTS if i != inv_id}
    red = {i for i, v in others.items() if v in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ObservabilityConformance):
    plugin_class = Good


# Registered plugins that break an invariant: a finding, kept visible, never weakened away.
KNOWN = {
    (
        "native",
        "OB-07",
    ): "a failing emitter makes on_transition raise before the other emitters and the stream get the record",
    (
        "native",
        "OB-11",
    ): "a record holding a non-string dict key or a cycle is handed to the emitters, which cannot write it",
}


def _otel_sink(tmp_path_factory: pytest.TempPathFactory):
    """The OpenTelemetry sink of library-telemetry, on a spans file and, when asked, a collector."""
    pytest.importorskip("opentelemetry.sdk")
    from mas.library.standard.lib.observability.native.transform import TransformContext
    from mas.library.telemetry.plugins.otel_plugin import create_otel_plugin

    def make(endpoint: str | None = None):
        return create_otel_plugin(
            spans_path=tmp_path_factory.mktemp("otel") / "spans.jsonl",
            context=TransformContext(agent_id="planner", run_id="run-1"),
            app_name="kit",
            mas_id="kit",
            otlp_endpoint=endpoint,
        )

    return make


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "observability")


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
@pytest.mark.parametrize("name", _registered())
def test_registered_sink_holds(name: str, inv_id: str, request: pytest.FixtureRequest) -> None:
    if (name, inv_id) in KNOWN:
        request.applymarker(pytest.mark.xfail(strict=True, reason=KNOWN[(name, inv_id)]))
    cls = get_registry().resolve_by_type("observability", name).load_class()
    (row,) = run_invariants(ObservabilitySubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"


# The OpenTelemetry sink is not in the registry (it needs the telemetry library); it is held to the same invariants.
KNOWN_OTEL: dict[str, str] = {}


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
def test_otel_sink_holds(
    inv_id: str,
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")  # the exporter's own deadline: a dead collector is short
    if inv_id in KNOWN_OTEL:
        request.applymarker(pytest.mark.xfail(strict=True, reason=KNOWN_OTEL[inv_id]))
    make = _otel_sink(tmp_path_factory)
    sub = ObservabilitySubject(make, "otel", make_exporting=make)
    (row,) = run_invariants(sub, [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
