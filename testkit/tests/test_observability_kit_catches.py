#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The observability kit is mutation-tested: each broken sink turns its named invariant red; registered ones pass."""

from __future__ import annotations

import copy
import itertools
import json
import threading
import time
from typing import Any

import pytest
from mas.runtime.boundary.host_doors import api_for
from mas.runtime.boundary.obs.observability_plugin import ObservabilityPlugin
from mas.runtime.schema.observability import ObsEventKind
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

    FILTERS_BY_CATEGORY = True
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
            **({"trace_id": event.trace_id, "parent_span_id": event.parent_span_id} if event.trace_id else {}),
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

    USES = frozenset({"export.emit"})

    def __init__(self, emitters=(), endpoint: str = ""):
        super().__init__(emitters)
        self.endpoint = endpoint
        self._apis = api_for("observability", self, "exporting")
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

        import requests

        session = self._apis.export.emit(self.endpoint)  # the host's door gives the session the post goes with
        try:
            session.post(f"{self.endpoint}/v1/traces", data=json.dumps(self._body(), default=str).encode(), timeout=2)
        except requests.RequestException:
            pass
        self._sent = []


class ExportsNothing(Exporting):
    def flush(self) -> None:
        self._sent = []


class ExportRaises(Exporting):
    def flush(self) -> None:
        if not self.endpoint:
            return
        self._apis.export.emit(self.endpoint).post(f"{self.endpoint}/v1/traces", data=b"{}", timeout=2)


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


class LosesProvenance(Good):
    """Writes the record without the ids that tie it to the event that caused it."""

    def _record(self, event) -> dict:
        rec = super()._record(event)
        rec.pop("trace_id", None)
        rec.pop("parent_span_id", None)
        return rec


def verdict(cls: type, inv_id: str) -> str:
    exporting = (lambda ep: cls(endpoint=ep)) if issubclass(cls, Exporting) else None
    sub = ObservabilitySubject(cls, cls.__name__, make_exporting=exporting)
    rows = run_invariants(sub, [inv_id])
    return rows[0][2] if rows else "n/a"  # a check outside the contract of the sink leaves no row


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL = {
    ExportsNothing: {"OB-16"},  # it sends nothing, so nothing reached the collector through the door either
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
    (LosesProvenance, "OB-17"),
    (IgnoresExclude, "OB-14"),
    (FilterDropsMore, "OB-14"),
    (ExportsNothing, "OB-15"),
    (ExportRaises, "OB-15"),
    (ExportLeaks, "OB-15"),
]


def test_good_is_correct() -> None:
    want = dict.fromkeys(INVARIANTS, "ok") | {"OB-15": "n/a"}  # Good exports nowhere: no row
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
    # OB-16 is about the host's export door: its mutants are in test_api_gate_host_doors_catches
    assert {i for _, i in MUTANTS} | {"OB-16"} == set(INVARIANTS)


class TestGoodConformance(ObservabilityConformance):
    plugin_class = Good


# ---- a sink that exports spans, read through its tracer provider ---------------------------------------------------


RETURN = ObsEventKind.ENGINE_IO_RETURN.value


class SpanSink:
    """A reference span sink: a span for each call that ends, and one for each record a library publishes."""

    task = True

    def __init__(self, **_: Any) -> None:
        from types import SimpleNamespace

        from opentelemetry.sdk.trace import TracerProvider

        self._provider = TracerProvider()
        self._export = SimpleNamespace(provider=self._provider)
        self._tracer = self._provider.get_tracer("kit")
        self._open: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._closed = False

    def _attrs(self, start: Any) -> dict:
        out = {"mas.call.id": start.call_id, "mas.agent.id": start.agent_id, "session.id": f"kit_{start.session_id}"}
        if self.task:
            out["mas.task.id"] = start.task_id
        if start.trace_id:
            out["mas.trace_id"] = start.trace_id
            out["mas.parent_span_id"] = start.parent_span_id
        return out

    def on_transition(self, event: Any) -> None:
        with self._lock:
            if event.boundary_kind == "engine.io":
                self._open[event.call_id] = event
            elif event.boundary_kind == RETURN and event.call_id in self._open:
                start = self._open.pop(event.call_id)
                self._tracer.start_span("tool", attributes=self._attrs(start)).end()

    def on_record(self, record: dict) -> None:
        with self._lock:
            content = json.dumps(plain(record), sort_keys=True)
            self._tracer.start_span(
                "Record", attributes={"mas.boundary": "Record", "mas.record.content": content}
            ).end()

    def flush(self) -> None:
        self._provider.force_flush()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._provider.shutdown()


class SpanNoTask(SpanSink):
    task = False


class SpanDropsRecordFields(SpanSink):
    def on_record(self, record: dict) -> None:
        super().on_record({k: v for k, v in record.items() if k != "subject"})


class SpanReordered(SpanSink):
    """Holds the spans of a call until the next one has come, then writes the newer first."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self._held: list[Any] = []

    def on_transition(self, event: Any) -> None:
        if event.boundary_kind == RETURN and event.call_id in self._open:
            self._held.append(event)
            if len(self._held) % 2 == 0:
                for e in reversed(self._held[-2:]):
                    super().on_transition(e)
            return
        super().on_transition(event)

    def flush(self) -> None:
        for e in self._held[len(self._held) - len(self._held) % 2 :]:
            super().on_transition(e)
        super().flush()


class SpanWritesSecret(SpanSink):
    def _attrs(self, start: Any) -> dict:
        out = super()._attrs(start)
        args = start.attributes.get("tool_arguments")
        if isinstance(args, dict) and hasattr(args.get("token"), "reveal"):
            out["mas.tool.input"] = args["token"].reveal().decode()
        return out


class SpanLosesProvenance(SpanSink):
    def _attrs(self, start: Any) -> dict:
        out = super()._attrs(start)
        out.pop("mas.parent_span_id", None)
        return out


def span_subject(cls: type) -> ObservabilitySubject:
    from mas.testkit.contracts.observability import SpanReader

    return ObservabilitySubject(cls, cls.__name__, read=SpanReader)


SPAN_MUTANTS = [
    (SpanNoTask, "OB-04"),
    (SpanDropsRecordFields, "OB-08"),
    (SpanReordered, "OB-03"),
    (SpanWritesSecret, "OB-13"),
    (SpanLosesProvenance, "OB-17"),
]


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
def test_a_good_span_sink_holds_what_it_writes_through_spans(inv_id: str) -> None:
    import opentelemetry.sdk  # noqa: F401  (installed by `task install-dev`; missing is an error)

    rows = run_invariants(span_subject(SpanSink), [inv_id])
    assert all(r[2] == "ok" for r in rows), rows  # OB-14 and OB-15 do not concern it: no row


@pytest.mark.parametrize(("cls", "inv_id"), SPAN_MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in SPAN_MUTANTS])
def test_a_broken_span_sink_is_caught(cls: type, inv_id: str) -> None:
    import opentelemetry.sdk  # noqa: F401  (installed by `task install-dev`; missing is an error)

    (row,) = run_invariants(span_subject(cls), [inv_id])
    assert row[2] in ("fail", "error"), row


def test_a_sink_with_no_emitters_and_no_reader_fails() -> None:
    # kills: reading nothing and reporting it as held, or as not checked
    (row,) = run_invariants(ObservabilitySubject(SpanSink, "SpanSink"), ["OB-03"])
    assert row[2] in ("fail", "error"), row


class NoFilter(Good):
    """A sink with no category filter: it does not declare one, so the filter invariant is not in its contract."""

    FILTERS_BY_CATEGORY = False


def test_a_sink_that_declares_no_filter_and_no_export_is_not_held_to_them() -> None:
    # kills: the filter and export invariants run on, or listed as skipped for, a sink that declares neither
    assert run_invariants(ObservabilitySubject(NoFilter, "NoFilter"), ["OB-14", "OB-15"]) == []
    assert run_invariants(ObservabilitySubject(Good, "Good"), ["OB-15"]) == []


class SaysItFilters(Good):
    """Declares a category filter and writes every category."""

    def _allowed(self, rec: dict) -> bool:
        return True


def test_a_sink_that_declares_a_filter_and_does_not_filter_is_red() -> None:
    # kills: a declared filter left unchecked
    assert verdict(SaysItFilters, "OB-14") in ("fail", "error")


class SaysItExports(Good):
    """Declares an export to a collector and sends nothing."""

    USES = frozenset({"export.emit"})


def test_a_sink_that_declares_an_export_and_sends_nothing_is_red() -> None:
    # kills: a declared export left unchecked
    sub = ObservabilitySubject(SaysItExports, "SaysItExports", make_exporting=lambda ep: SaysItExports())
    (row,) = run_invariants(sub, ["OB-15"])
    assert row[2] in ("fail", "error"), row


def test_a_sink_that_declares_an_export_and_gives_the_kit_no_way_to_build_it_is_red() -> None:
    # kills: an export the kit cannot run being excused
    (row,) = run_invariants(ObservabilitySubject(SaysItExports, "SaysItExports"), ["OB-15"])
    assert row[2] in ("fail", "error"), row
