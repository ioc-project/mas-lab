#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The observability conformance kit.

An observability plugin is a read-mode sink. The kernel hands it every transition (``on_transition``) and every
record a library publishes (``on_record``), the same objects to every sink, and carries on whatever it does. A sink
must therefore watch without touching: it never raises into the run, never edits what it is given, writes what it
saw in the order it saw it, keeps one agent's records apart from another's, and stays sound when closed twice or fed
from several threads.

What a sink wrote is read through its ``emitters`` (a list of objects with ``emit``, ``flush`` and ``close``): the kit
replaces them by its own recording ones and calls the plugin's ``__post_init__`` if it has one. A sink that writes
elsewhere (a span exporter) says how to read it (``read``); a sink the kit cannot read fails, it is not excused.

What a sink declares is read from its class: ``FILTERS_BY_CATEGORY`` (it takes ``categories_include`` and
``categories_exclude``) and ``export.emit`` in ``USES`` (it sends what it saw to an OTLP collector).

Run it from the command line, ``mas-ctl verify --plugin observability native``, or in pytest::

    class TestMySink(ObservabilityConformance):
        plugin_class = MySink
"""

from __future__ import annotations

import copy
import dataclasses
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

VOLATILE = {"timestamp", "ts", "time"}
AGENTS = ("planner", "worker-é", "a" * 40)


@dataclass
class ObservabilitySubject:
    make: Callable[[], Any]
    name: str
    # Optional: builds a fresh sink that exports to the collector at this endpoint (a span or log exporter); required of
    # a sink that declares ``export.emit``.
    make_exporting: Callable[[str], Any] | None = None
    # Optional: a sink that does not write through an ``emitters`` list says how to read what it wrote: given a fresh
    # sink and the taps to deliver to, it returns the object the checks feed in place of the sink (see ``SpanReader``).
    read: Callable[[Any, list["Tap"]], Any] | None = None
    # The sink class, when ``make`` is not the class itself and calling it to find out would be wasteful.
    plugin: type | None = None

    def plugin_class(self) -> type:
        if self.plugin is not None:
            return self.plugin
        if isinstance(self.make, type):
            return self.make
        p = self.make()
        try:
            return type(p)
        finally:
            close(p)


def declared(subject: ObservabilitySubject) -> set[str]:
    """The optional features the sink class declares (``FILTERS_BY_CATEGORY``, ``export.emit`` in ``USES``)."""
    cls = subject.plugin_class()
    features = set()
    if getattr(cls, "FILTERS_BY_CATEGORY", False):
        features.add("category_filter")
    from mas.runtime.boundary.apis import declared_uses

    if "export.emit" in declared_uses(cls, "observability"):
        features.add("exports")
    return features


class Tap:
    """An emitter that keeps what the plugin writes, as the plugin made it (a copy: later edits show nothing)."""

    def __init__(self, fail: bool = False) -> None:
        self.records: list[dict] = []
        self.fail = fail
        self.closed = False
        self._lock = threading.Lock()

    def emit(self, record: dict) -> None:
        if self.fail:
            raise OSError("the disk is full")
        with self._lock:
            self.records.append(copy.deepcopy(record))

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _plugin(s: ObservabilitySubject, *taps: Tap) -> Any:
    """A fresh plugin that writes to ``taps``; it fails when it has no ``emitters`` and no reader to read it by."""
    p = s.make()
    if not taps:
        return p
    if s.read is not None:
        return s.read(p, list(taps))
    if not isinstance(getattr(p, "emitters", None), list):
        close(p)
        raise AssertionError("the plugin writes through no `emitters` list and the kit has no reader for it")
    p.emitters[:] = list(taps)
    post = getattr(p, "__post_init__", None)
    if callable(post):
        post()
    return p


def seen(p: Any, tap: Tap) -> list[dict]:
    """What the plugin has written so far: a sink that buffers is asked to flush first."""
    p.flush()
    return tap.records


def close(p: Any) -> None:
    try:
        p.close()
    except Exception:  # noqa: BLE001  (a plugin that cannot close is reported by OB-07, not here)
        pass


def _event(i: int, *, agent: str = "planner", contract: str = "tool", symbol: str = "TOOL_CALL", **attrs: Any) -> Any:
    from mas.runtime.boundary.obs.transition import TransitionEvent

    return TransitionEvent(
        contract_id=contract,
        mealy_symbol=symbol,
        phase="start",
        agent_id=agent,
        run_id="run-1",
        session_id=f"session-{agent}",
        task_id=f"task-{agent}",
        correlation_id=i,
        call_id=f"call-{agent}-{i}",
        boundary_kind="engine.io",
        attributes={"op": symbol, "tool_name": "lookup", "tool_arguments": {"q": f"question {i}"}, **attrs},
    )


class _Odd:
    def __repr__(self) -> str:
        return "<odd>"


def _hostile() -> list[dict]:
    """Attribute sets a real tool or model can put in a transition: every sink must take them."""
    return [
        {},
        {"tool_arguments": None},
        {"tool_arguments": {"nested": [{"deep": [1, 2.5, None, True]}], "é": "ü"}},
        {"tool_arguments": {1: {2, 3}}},
        {"tool_arguments": _Odd()},
        {"tool_arguments": b"\xff\xfe"},
        {"tool_arguments": "é\n\x00" * 5000},
        {"tool_arguments": float("nan")},
        {"tool_result": "x" * 200_000},
        {"tool_name": None},
        {"model": "m", "content": [{"type": "text", "text": "hi"}]},
    ]


def _records(i: int = 0, n: int = 1) -> list[dict]:
    return [
        {"kind": "identity.checked", "source": "identity", "ts": 1_700_000_000_000 + i, "subject": "agent-é", "n": i},
        {"kind": "lab.step", "source": "lab", "detail": {"nested": [1, {"x": None}], "obj": _Odd()}},
        {"kind": "bare"},
        {},
    ][: max(n, 4)]


def _stable(rec: dict) -> dict:
    """The record without the clock, as data (an object that is not JSON compares by its text)."""
    return {k: v for k, v in json.loads(json.dumps(rec, default=str)).items() if k not in VOLATILE}


def _feed(p: Any, events: list) -> None:
    for e in events:
        p.on_transition(e)


def _script(agent: str, n: int = 6, first: int = 1) -> list:
    return [_event(first + i, agent=agent, tool_arguments={"q": f"{agent}-{i}"}) for i in range(n)]


@invariant("OB-01", "It takes any transition and any record without raising into the run.")
def _never_raises(s: ObservabilitySubject) -> None:
    p = s.make()
    try:
        for i, attrs in enumerate(_hostile()):
            for contract, symbol in (
                ("tool", "TOOL_CALL"),
                ("model", "LLM_CALL"),
                ("orchestrator", "USER_INPUT"),
                ("x", "?"),
            ):
                try:
                    p.on_transition(_event(100 + i, contract=contract, symbol=symbol, **attrs))
                except Exception as exc:
                    raise AssertionError(
                        f"on_transition({contract}/{symbol}, {list(attrs)}) raised {type(exc).__name__}: {exc}"
                    ) from exc
        for rec in _records():
            try:
                p.on_record(copy.deepcopy(rec))
            except Exception as exc:
                raise AssertionError(f"on_record({rec!r:.80}) raised {type(exc).__name__}: {exc}") from exc
    finally:
        close(p)


@invariant(
    "OB-02", "It does not change what it is given: every other sink and the live stream see the same event and record."
)
def _no_mutation(s: ObservabilitySubject) -> None:
    p = s.make()
    try:
        for i, attrs in enumerate(_hostile()):
            e = _event(200 + i, **attrs)
            before = repr(e.to_dict())
            p.on_transition(e)
            assert repr(e.to_dict()) == before, f"on_transition changed the event (attributes {list(attrs)})"
        for rec in _records():
            before = repr(rec)
            p.on_record(rec)
            assert repr(rec) == before, f"on_record changed the record {before:.80}"
    finally:
        close(p)


@invariant(
    "OB-03", "What it writes is in the order it was told: records of a run come out in the order the events went in."
)
def _ordered(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        order = [7, 2, 9, 1, 8, 3, 6, 4, 5]
        _feed(p, [_event(i) for i in order])
        out = [r["correlation_id"] for r in seen(p, tap) if "correlation_id" in r]
        assert out, "the plugin wrote no record that names a correlation id"
        assert out == order, f"the events went in as {order} and came out as {out}"
    finally:
        close(p)


@invariant(
    "OB-04",
    "A record names the agent, the session and the task of the event it comes from, and an event is not written twice.",
)
def _attribution(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        events = [_event(i, agent=a) for i, a in enumerate(AGENTS * 2, start=1)]
        _feed(p, events)
        by_call = {}
        for r in seen(p, tap):
            if r.get("call_id"):
                by_call.setdefault(r["call_id"], []).append(r)
        assert by_call, "the plugin wrote no record that names a call id"
        for e in events:
            got = by_call.get(e.call_id, [])
            assert len(got) == 1, f"event {e.call_id} was written {len(got)} times"
            r = got[0]
            for field, want in (("agent_id", e.agent_id), ("session_id", e.session_id), ("task_id", e.task_id)):
                assert r.get(field) == want, f"event {e.call_id}: {field} is {r.get(field)!r}, the event says {want!r}"
    finally:
        close(p)


@invariant("OB-05", "It is a function of its events: two fresh sinks fed the same events write the same records.")
def _deterministic(s: ObservabilitySubject) -> None:
    runs = []
    for _ in range(2):
        tap = Tap()
        p = _plugin(s, tap)
        try:
            _feed(p, [e for a in AGENTS for e in _script(a)])
            for rec in _records():
                p.on_record(copy.deepcopy(rec))
            out = list(seen(p, tap))
        finally:
            close(p)
        runs.append([_stable(r) for r in out])
    assert runs[0], "the plugin wrote nothing for a run of events"
    assert runs[0] == runs[1], "two sinks fed the same events wrote different records"


@invariant(
    "OB-06", "Agents are apart: one agent's records are the same alone as when other agents' events come between."
)
def _agents_isolated(s: ObservabilitySubject) -> None:
    alone_tap, mixed_tap = Tap(), Tap()
    alone = _plugin(s, alone_tap)
    mixed = _plugin(s, mixed_tap)
    try:
        _feed(alone, _script("planner"))
        noise = [e for a in AGENTS[1:] for e in _script(a, n=4, first=50)]
        mine = _script("planner")
        for i, e in enumerate(mine):
            mixed.on_transition(e)
            mixed.on_transition(noise[i % len(noise)])
        pick = lambda p, tap: [_stable(r) for r in seen(p, tap) if r.get("agent_id") == "planner"]  # noqa: E731
        assert pick(alone, alone_tap), "the plugin wrote no record for the agent"
        assert pick(alone, alone_tap) == pick(mixed, mixed_tap), (
            "other agents' events changed what was written for one agent"
        )
    finally:
        close(alone)
        close(mixed)


@invariant("OB-07", "One emitter failing does not stop the others, and does not raise into the run.")
def _failing_emitter(s: ObservabilitySubject) -> None:
    broken, tap = Tap(fail=True), Tap()
    p = _plugin(s, broken, tap)
    try:
        for i in (1, 2):
            try:
                p.on_transition(_event(i))
            except Exception as exc:
                raise AssertionError(f"a failing emitter made on_transition raise {type(exc).__name__}: {exc}") from exc
        for rec in _records()[:2]:
            try:
                p.on_record(copy.deepcopy(rec))
            except Exception as exc:
                raise AssertionError(f"a failing emitter made on_record raise {type(exc).__name__}: {exc}") from exc
        out = seen(p, tap)
        assert out, "the emitter after a failing one received nothing"
        assert [r["correlation_id"] for r in out if "correlation_id" in r] == [1, 2], (
            "the emitter after a failing one lost transitions"
        )
        assert any(r.get("kind") == "identity.checked" for r in out), "it lost a record after an emitter failed"
    finally:
        close(p)


@invariant("OB-08", "A record a library publishes is written whole: every field it had is kept, once.")
def _records_kept(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        rec = {"kind": "identity.checked", "source": "identity", "ts": 1_700_000_000_123, "subject": "agent-é", "n": 3}
        p.on_record(copy.deepcopy(rec))
        got = [r for r in seen(p, tap) if r.get("subject") == "agent-é"]
        assert len(got) == 1, f"the record was written {len(got)} times"
        lost = {k: v for k, v in rec.items() if got[0].get(k) != v}
        assert not lost, f"the record lost or changed {lost}"
    finally:
        close(p)


@invariant(
    "OB-17",
    "A record keeps where its event came from: the trace id and the cause span of a transition are written as they "
    "were, so what a child agent did can be tied to the message that caused it.",
)
def _provenance_kept(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        trace, cause = "ab" * 16, "cd" * 8
        events = [
            dataclasses.replace(_event(i, agent=a, tool_arguments={"q": a}), trace_id=trace, parent_span_id=cause)
            for i, a in enumerate(("planner", "worker-é"), start=1)
        ]
        _feed(p, events)
        by_call = {r["call_id"]: r for r in seen(p, tap) if r.get("call_id")}
        for e in events:
            r = by_call.get(e.call_id)
            assert r is not None, f"event {e.call_id} was not written"
            for name, want in (("trace_id", trace), ("parent_span_id", cause)):
                assert r.get(name) == want, f"event {e.call_id}: {name} is {r.get(name)!r}, the event says {want!r}"
    finally:
        close(p)


@invariant(
    "OB-09", "Flushing and closing can be repeated: after close nothing is lost, and a second close does no harm."
)
def _close_twice(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    _feed(p, _script("planner", n=3))
    p.flush()
    n = len(tap.records)
    try:
        p.flush()
        p.close()
        p.close()
        p.flush()
    except Exception as exc:
        raise AssertionError(f"flush/close/close/flush raised {type(exc).__name__}: {exc}") from exc
    assert len(tap.records) == n, "flushing again or closing wrote or lost records"
    q = s.make()
    try:
        q.close()
        q.close()
    except Exception as exc:
        raise AssertionError(
            f"a sink that never saw an event cannot be closed twice: {type(exc).__name__}: {exc}"
        ) from exc


@invariant(
    "OB-10", "Several threads feeding it at once lose nothing and mix nothing: each agent's records are as if alone."
)
def _threads(s: ObservabilitySubject) -> None:
    seq_tap, par_tap = Tap(), Tap()
    seq, par = _plugin(s, seq_tap), _plugin(s, par_tap)
    try:
        scripts = {a: _script(a, n=30) for a in AGENTS}
        for a in AGENTS:
            _feed(seq, scripts[a])
        errors: list[BaseException] = []

        def run(agent: str) -> None:
            try:
                _feed(par, scripts[agent])
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(a,)) for a in AGENTS]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert not errors, f"a thread raised {errors[0]!r}"
        one, many = seen(seq, seq_tap), seen(par, par_tap)
        assert len(many) == len(one), f"{len(one)} records one agent at a time, {len(many)} with threads"
        for a in AGENTS:
            mine = lambda rows, a=a: [_stable(r) for r in rows if r.get("agent_id") == a]  # noqa: E731
            assert mine(many) == mine(one), f"the records of {a} differ when agents run at once"
    finally:
        close(seq)
        close(par)


def _json_ok(rec: dict) -> None:
    json.dumps(rec, default=str)


@invariant("OB-11", "What it writes is plain data a file can hold: every record is a dict that serialises to JSON.")
def _serialisable(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        loop: dict = {}
        loop["self"] = loop
        extra = [{"tool_arguments": {("a", "b"): 1}}, {"tool_result": loop}]
        for i, attrs in enumerate([*_hostile(), *extra]):
            p.on_transition(_event(300 + i, **attrs))
        for rec in [*_records(), {"kind": "k", "x": {("a", "b"): 1}}]:
            p.on_record(copy.deepcopy(rec))
        for r in seen(p, tap):
            assert isinstance(r, dict), f"a record is a {type(r).__name__}"
            try:
                _json_ok(r)
            except (TypeError, ValueError) as exc:
                raise AssertionError(f"a record does not serialise: {exc}: {r!r:.120}") from exc
    finally:
        close(p)


@invariant(
    "OB-12",
    "Beside a sink that raises, it still sees every transition, in order, and the kernel log is untouched.",
)
def _beside_a_raising_sink(s: ObservabilitySubject) -> None:
    from mas.runtime.boundary.obs.operator import ObservabilityOperator

    class Raiser:
        def on_transition(self, event: Any) -> None:
            raise RuntimeError("this sink is broken")

    tap = Tap()
    p = _plugin(s, tap)
    try:
        op = ObservabilityOperator()
        op.subscribe(Raiser())
        op.subscribe(p)
        op.subscribe(Raiser())
        order = [41, 11, 31, 21]
        for i in order:
            op._dispatch_transition(_event(i))
        out = [r["correlation_id"] for r in seen(p, tap) if "correlation_id" in r]
        assert out, "the plugin wrote no record that names a correlation id"
        assert out == order, f"beside a raising sink it saw {order} as {out}"
        assert op.events == [], "dispatching a transition changed the kernel's event log"
    finally:
        close(p)


WORD = "0bs-S3cret-7c2e"


def _secret_leaves() -> tuple[Any, dict, dict]:
    from mas.runtime.secrets.value import SecretValue

    secret = SecretValue(WORD.encode(), name="kit-token")
    attrs = {"tool_arguments": {"token": secret, "nested": [1, secret, {"deep": secret}], "plain": "ok"}}
    rec = {"kind": "lab.step", "source": "lab", "token": secret, "detail": {"list": [secret, {"deep": secret}]}}
    return secret, attrs, rec


def _holds_word(text: str) -> bool:
    return WORD in text or WORD.encode().hex() in text


@invariant(
    "OB-13",
    "A secret handed in as an opaque value, in a transition or a record at any depth, is written opaque: nothing "
    "the sink wrote holds its bytes.",
)
def _no_secret(s: ObservabilitySubject) -> None:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        _, attrs, rec = _secret_leaves()
        for contract, symbol in (("tool", "TOOL_CALL"), ("model", "LLM_CALL"), ("orchestrator", "USER_INPUT")):
            p.on_transition(
                _event(500, contract=contract, symbol=symbol, content=[{"type": "text", "text": "hi"}], **attrs)
            )
        p.on_record(rec)
        out = seen(p, tap)
        assert out, "the plugin wrote nothing for a transition and a record that hold a secret"
        for r in out:
            text = json.dumps(r, default=str)
            assert not _holds_word(text), f"a secret was written in the clear: {text[:200]!r}"
    finally:
        close(p)


def _category(rec: dict) -> str:
    return str(rec.get("category") or rec.get("kind") or "")


def _matches(rec: dict, item: str) -> bool | None:
    """True when the record's category is the item (or below it), False when no rule can match it, else None."""
    cat = _category(rec)
    if cat == item or cat.startswith(f"{item}."):
        return True
    return None if rec.get("kind") == item else False


def _filtered_run(s: ObservabilitySubject, include: tuple, exclude: tuple) -> list[dict]:
    tap = Tap()
    p = _plugin(s, tap)
    try:
        p.categories_include, p.categories_exclude = include, exclude
        _feed(p, [_event(i, agent=a) for i, a in enumerate(AGENTS, start=1)])
        for rec in _records():
            p.on_record(copy.deepcopy(rec))
        return [_stable(r) for r in seen(p, tap)]
    finally:
        close(p)


@invariant(
    "OB-14",
    "A sink that filters by category (it declares FILTERS_BY_CATEGORY) drops a category it "
    "excludes, writes only a category it includes, lets exclude win, and changes nothing else about what it writes.",
)
def _category_filter(s: ObservabilitySubject) -> None:
    base = _filtered_run(s, (), ())
    cats = sorted({_category(r) for r in base if _category(r)})
    assert len(cats) >= 2, (
        f"the sink declares a category filter and wrote records of {len(cats)} categor(ies) for a run of three "
        "agents and four records: there is nothing to filter"
    )
    for item in cats:
        kept = _filtered_run(s, (), (item,))
        for r in base:
            m = _matches(r, item)
            if m is True:
                assert r not in kept, f"excluding {item!r} still wrote a record of category {_category(r)!r}"
            if m is False:
                assert r in kept, f"excluding {item!r} dropped a record of category {_category(r)!r}"
        only = _filtered_run(s, (item,), ())
        for r in base:
            m = _matches(r, item)
            if m is True:
                assert r in only, f"including {item!r} dropped a record of category {_category(r)!r}"
            if m is False:
                assert r not in only, f"including only {item!r} wrote a record of category {_category(r)!r}"
        both = _filtered_run(s, (item,), (item,))
        assert not [r for r in both if _matches(r, item) is True], f"{item!r} included and excluded was written"
    assert _filtered_run(s, (), ()) == base, "a filter that names nothing changed what is written"


class _Collector:
    """A collector on loopback: it keeps what is posted to it (decompressed), as a real one would receive it."""

    def __init__(self) -> None:
        import gzip
        import zlib
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.bodies: list[bytes] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                enc = (self.headers.get("content-encoding") or "").lower()
                try:
                    body = (
                        gzip.decompress(body) if enc == "gzip" else zlib.decompress(body) if enc == "deflate" else body
                    )
                except Exception:  # noqa: BLE001
                    pass
                outer.bodies.append(body)
                self.send_response(200)
                self.send_header("content-length", "0")
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _free_endpoint() -> str:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


def _run_exporting(p: Any) -> None:
    _, attrs, rec = _secret_leaves()
    for i, a in enumerate(AGENTS, start=1):
        p.on_transition(_event(600 + i, agent=a, **attrs))
    p.on_record(rec)
    p.on_record(copy.deepcopy(_records()[0]))
    p.flush()


@invariant(
    "OB-15",
    "A sink that exports to a collector delivers what it saw to it, holds no secret in what it sends, and a "
    "collector that is down raises nothing into the run and does not hold it up.",
)
def _exporter(s: ObservabilitySubject) -> None:
    import time

    assert s.make_exporting is not None, "the sink declares export.emit and the kit cannot build it over one"
    collector = _Collector()
    try:
        p = s.make_exporting(collector.endpoint)
        try:
            try:
                _run_exporting(p)
                p.close()
            except Exception as exc:
                raise AssertionError(f"exporting to a live collector raised {type(exc).__name__}: {exc}") from exc
        finally:
            close(p)
        assert collector.bodies, "after flush the collector received nothing"
        assert any(collector.bodies), "the collector received only empty requests"
        for body in collector.bodies:
            assert not _holds_word(body.decode("latin-1")), "a secret was sent to the collector in the clear"
    finally:
        collector.stop()
    dead = s.make_exporting(_free_endpoint())
    started = time.monotonic()
    try:
        try:
            _run_exporting(dead)
            dead.close()
        except Exception as exc:
            raise AssertionError(f"a collector that is down made the sink raise {type(exc).__name__}: {exc}") from exc
    finally:
        close(dead)
    waited = time.monotonic() - started
    assert waited < 10, f"a collector that is down held the run for {waited:.0f}s"


@invariant(
    "OB-16",
    "A sink sends what it saw to a collector only through the host's export.emit door and only when it declared it: "
    "an API it did not declare refuses with a typed error and one trace event and opens nothing, a sink that did not "
    "declare it opens no connection, and one that did sends through the door, never around it.",
)
def _export_door(s: ObservabilitySubject) -> None:
    from mas.runtime.boundary import host_doors
    from mas.runtime.boundary.apis import declared_uses
    from mas.testkit.contracts.base import probe_undeclared
    from mas.testkit.contracts.host_door_probes import counted, door_calls, socket_guard

    cls = s.plugin_class()
    doors, calls = counted(host_doors.DOORS, ("export.emit",))
    for declared_set in (declared_uses(cls, "observability"), frozenset()):
        bad = probe_undeclared(
            "observability",
            cls.__name__,
            declared_set,
            doors,
            args={"export.emit": (("http://127.0.0.1:9",), {})},
            probe=lambda: tuple(calls),
        )
        assert not bad, "; ".join(bad)
    if "export.emit" not in declared_uses(cls, "observability"):
        with socket_guard() as opened:
            p = s.make()
            try:
                _run_exporting(p)
            finally:
                close(p)
        assert not opened, f"the sink did not declare export.emit and still opened a connection to {opened[:2]}"
        return
    assert s.make_exporting is not None, "the sink declares export.emit and the kit cannot build it over a collector"
    collector = _Collector()
    try:
        with door_calls("export.emit") as through:
            p = s.make_exporting(collector.endpoint)
            try:
                _run_exporting(p)
                p.close()
            finally:
                close(p)
        assert collector.bodies, "after flush the collector received nothing"
        assert through, "what the collector received was sent without the host's export.emit door"
    finally:
        collector.stop()


class SpanReader:
    """What the kit feeds in place of a sink that exports spans, so that what it exported can be read.

    A span exists only when its call has ended, and the kernel ends a call with a return: this feeds, after each
    transition that opens a call, the return that closes it. Every span that is finished goes to the taps as a record
    of the kit's vocabulary (the call, the agent and the session the span names; the correlation id the kit gave that
    call) through an in-memory span exporter on the sink's own tracer provider, and a record a library published
    comes back as it was, from the span that carries it. ``flush`` waits until the provider has exported.
    """

    def __init__(self, plugin: Any, taps: list[Tap]) -> None:
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        self._plugin, self._taps = plugin, taps
        self._corr: dict[str, int] = {}
        self._lock = threading.Lock()
        self._provider = plugin._export.provider
        for tap in taps:  # one exporter for each tap, as one emitter each: one that fails does not stop the next
            self._provider.add_span_processor(SimpleSpanProcessor(_TapExporter(self, tap)))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._plugin, name)

    def on_transition(self, event: Any) -> None:
        import dataclasses

        from mas.runtime.schema.observability import ObsEventKind

        if event.call_id:
            with self._lock:
                self._corr[event.call_id] = event.correlation_id
        self._plugin.on_transition(event)
        op = event.attributes.get("op") if isinstance(event.attributes, dict) else None
        if event.boundary_kind == ObsEventKind.ENGINE_IO.value and op in ("TOOL_CALL", "LLM_CALL"):
            self._plugin.on_transition(
                dataclasses.replace(
                    event,
                    boundary_kind=ObsEventKind.ENGINE_IO_RETURN.value,
                    attributes={"op": op, "text": "done", "tool_name": "lookup"},
                )
            )

    def on_record(self, record: dict) -> None:
        self._plugin.on_record(record)

    def flush(self) -> None:
        self._plugin.flush()

    def close(self) -> None:
        self._plugin.close()

    def records(self, span: Any) -> list[dict]:
        attrs = dict(span.attributes or {})
        if attrs.get("mas.boundary") == "Record":
            try:
                rec = json.loads(attrs.get("mas.record.content", ""))
            except ValueError:
                return []
            return [rec] if isinstance(rec, dict) else []
        call = attrs.get("mas.call.id")
        if not call:
            return []  # the session and the graph spans: they belong to the run, not to a call
        with self._lock:
            corr = self._corr.get(str(call))
        out = {
            "kind": span.name,
            "call_id": call,
            "agent_id": attrs.get("mas.agent.id") or attrs.get("agent_id"),
            "session_id": _session_of(attrs.get("session.id")),
            "task_id": attrs.get("mas.task.id"),
            "tool_name": attrs.get("mas.tool.name"),
            "input": attrs.get("mas.tool.input"),
            "output": attrs.get("mas.tool.output"),
            "status": attrs.get("mas.status"),
            "trace_id": attrs.get("mas.trace_id"),
            "parent_span_id": attrs.get("mas.parent_span_id"),
        }
        if corr is not None:
            out["correlation_id"] = corr
        return [out]


def _session_of(span_session: Any) -> Any:
    """The session as the event named it: a span names it ``<application>_<session>``."""
    text = str(span_session or "")
    return text.removeprefix("kit_") if text else None


class _TapExporter:
    """A span exporter that hands each finished span to the taps (a tap that raises is the sink's emitter failing)."""

    def __init__(self, reader: SpanReader, tap: Tap) -> None:
        self._reader, self._tap = reader, tap

    def export(self, spans: Any) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        for span in spans:
            for rec in self._reader.records(span):
                self._tap.emit(rec)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def _span_sink(cls: type, name: str, params: dict) -> ObservabilitySubject:
    """The OpenTelemetry sink as it runs: built over a spans file and, when asked, a collector, and read through the
    spans its tracer provider exports."""
    import tempfile
    from pathlib import Path

    from mas.library.standard.lib.observability.native.transform import TransformContext
    from mas.library.telemetry.plugins.otel_plugin import create_otel_plugin

    def make(endpoint: str | None = None, **kw: Any) -> Any:
        import os

        # The exporter's own deadline (an OpenTelemetry setting, not the plugin's): a collector that is down is then
        # given up on after seconds, as a deployment that sets it would have it.
        old = os.environ.get("OTEL_EXPORTER_OTLP_TIMEOUT")
        if endpoint:
            os.environ["OTEL_EXPORTER_OTLP_TIMEOUT"] = "1"
        try:
            return _build(endpoint, **kw)
        finally:
            if endpoint and old is None:
                os.environ.pop("OTEL_EXPORTER_OTLP_TIMEOUT", None)
            elif endpoint:
                os.environ["OTEL_EXPORTER_OTLP_TIMEOUT"] = old

    def _build(endpoint: str | None = None, **kw: Any) -> Any:
        return create_otel_plugin(
            spans_path=Path(tempfile.mkdtemp(prefix="mas-kit-otel-")) / "spans.jsonl",
            context=TransformContext(agent_id="planner", run_id="run-1"),
            app_name="kit",
            mas_id="kit",
            otlp_endpoint=endpoint,
            extensions=True,  # a record a library publishes is a span only with extensions on
            **{**params, **kw},
        )

    return ObservabilitySubject(make, name, make_exporting=make, read=SpanReader, plugin=cls)


def subject_for(cls: type, plugin_name: str, params: dict) -> ObservabilitySubject:
    """The subject of a registered sink: the OpenTelemetry sink is built the way a run builds it and read through its
    spans; any other is the class built with ``params``."""
    if cls.__module__.endswith("otel_plugin"):
        return _span_sink(cls, plugin_name, params)
    return ObservabilitySubject(lambda **kw: cls(**{**params, **kw}), plugin_name, plugin=cls)


def run_invariants(subject: ObservabilitySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("observability", declared(subject)))


class ObservabilityConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ObservabilitySubject:
        return ObservabilitySubject(self.make_plugin, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        why = Applies("observability", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
