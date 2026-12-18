#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The transport classifier conformance kit.

A protocol plugin gives the telemetry intake a classifier. Intake copies each SDK span of a scope the classifier owns
into a ``SpanView`` and asks ``classify_start`` and ``classify_end``; the answer is ``Drop`` (noise, or a call the hooks
already report), ``Emit`` (fields of a native ``TransportEvent``) or ``Passthrough`` (an unknown span, kept as an
internal event). Intake runs inside the protocol caller's own span calls: a classifier that raises costs the caller
that span's event, and one that answers wrongly puts a wrong record in the graph.

What a classifier declares decides what is asked of it: an SDK scope (``scope_names()``), mapped span names
(``mapped_span_names()``), aliases (``aliases()``) and spans of calls the hooks report (``hooked_spans``). One that
owns no scope has its events from the hooks and classifies no SDK span.

The kit asks it over spans with any name, scope, kind and attributes, hostile ones included (``None`` values, bytes,
huge text, nested maps).

Run it from the command line, ``mas-ctl verify --plugin transport_classifier mcp``, or in pytest::

    class TestMyClassifier(TransportClassifierConformance):
        plugin_class = MyClassifier
"""

from __future__ import annotations

import copy
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from mas.runtime.schema.transport import INTERNAL, SIDES, SOURCE_SDK_SPAN, TRANSPORT_KINDS, TransportEvent
from mas.runtime.transport.classifier import Alias, AliasTable, Drop, Emit, Passthrough, SpanView
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class TransportClassifierSubject:
    make: Callable[[], Any]
    name: str


def declared(subject: TransportClassifierSubject) -> set[str]:
    """The optional features the classifier declares: what its scope, mapped names, aliases and hooked spans say."""
    p = subject.make()
    features = set()
    if p.scope_names():
        features.add("sdk_scope")
    if p.mapped_span_names():
        features.add("mapped_names")
    if p.aliases().events:
        features.add("aliases")
    if getattr(p, "hooked_spans", None):
        features.add("hooked_spans")
    return features


ATTRIBUTES: list[dict[str, Any]] = [
    {},
    {"mcp.method.name": "tools/call"},
    {"mcp.method.name": "tools/list"},
    {"mcp.method.name": "initialize", "jsonrpc.request.id": 7},
    {"mcp.method.name": "ping", "gen_ai.tool.name": "t", "error.type": "Boom"},
    {"mcp.method.name": None, "jsonrpc.request.id": None, "gen_ai.tool.name": None, "error.type": None},
    {"mcp.method.name": 5, "jsonrpc.request.id": [1], "gen_ai.tool.name": {"a": 1}, "error.type": b"\xff\x00"},
    {"a2a.task.id": "t1", "rpc.method": "message/send", "peer.service": "é密🔑"},
    {"big": "z" * 1_000_000, "mcp.method.name": "x" * 100_000},
    {"nested": {"a": [1, {"b": None}]}, "n": float("nan"), "t": (1, 2)},
]
NAMES = (
    "",
    "x",
    "é密🔑",
    "send_message",
    "a2a.client.transports.jsonrpc.JsonRpcTransport.send_message",
    "a2a.server.events.event_queue_v2.EventQueueSource.enqueue_event",
    "tools/call",
    "initialize",
    "n" * 10_000,
)
KINDS = ("CLIENT", "SERVER", "INTERNAL", "PRODUCER", "")


def _scopes(p: Any) -> list[str]:
    return [*p.scope_names(), "some-other-library", ""]


def spans(p: Any) -> list[SpanView]:
    out = []
    for i, name in enumerate(NAMES):
        for j, scope in enumerate(_scopes(p)):
            for k, attrs in enumerate(ATTRIBUTES):
                out.append(
                    SpanView(
                        name=name,
                        scope_name=scope,
                        kind=KINDS[(i + j + k) % len(KINDS)],
                        attributes=copy.deepcopy(attrs),
                        span_id=("" if k == 0 else f"{i:02x}{j:02x}{k:02x}"),
                        status=("OK", "ERROR", "")[k % 3],
                        end_time_ns=2_000_000_000,
                        start_time_ns=1_000_000_000,
                    )
                )
    return out


def _decide(p: Any, span: SpanView) -> tuple[Any, Any]:
    return p.classify_start(span), p.classify_end(span)


@invariant("TC-01", "It answers Drop, Emit or Passthrough for any span, at start and at end, and never raises.")
def _total(s: TransportClassifierSubject) -> None:
    p = s.make()
    began = time.monotonic()
    for span in spans(p):
        for when, call in (("start", p.classify_start), ("end", p.classify_end)):
            try:
                got = call(span)
            except Exception as exc:
                raise AssertionError(
                    f"classify_{when}({span.name[:40]!r}, scope {span.scope_name!r}) raised {type(exc).__name__}: {exc}"
                ) from exc
            assert isinstance(got, (Drop, Emit, Passthrough)), (
                f"classify_{when}({span.name[:40]!r}) answered a {type(got).__name__}"
            )
            if isinstance(got, Emit):
                assert isinstance(got.event_fields, Mapping), f"classify_{when}: Emit holds no mapping of fields"
    assert time.monotonic() - began < 10.0, "classifying the spans took over 10 s: a span with large attributes is slow"


@invariant(
    "TC-02", "It is a function of the span: the same answer twice, the same as a fresh classifier, the span untouched."
)
def _pure(s: TransportClassifierSubject) -> None:
    used = s.make()
    for span in spans(used):
        before = copy.deepcopy(dict(span.attributes))
        first = _decide(used, span)
        assert dict(span.attributes) == before, f"classifying {span.name[:40]!r} changed its attributes"
        assert _decide(used, span) == first, f"{span.name[:40]!r} is classified differently the second time"
        assert _decide(s.make(), span) == first, (
            f"{span.name[:40]!r}: a classifier that has seen spans differs from a fresh one"
        )


@invariant("TC-03", "What it emits is a native event: a known kind and side, its own protocol, a correlation key.")
def _emits_events(s: TransportClassifierSubject) -> None:
    p = s.make()
    protocol = getattr(p, "protocol", None)
    assert isinstance(protocol, str) and protocol.strip(), f"the classifier has no protocol name: {protocol!r}"
    emitted = 0
    for span in spans(p):
        for when, decision in zip(("start", "end"), _decide(p, span), strict=True):
            if not isinstance(decision, Emit):
                continue
            emitted += 1
            f = dict(decision.event_fields)
            assert f.get("protocol") == protocol, (
                f"{when} of {span.name[:40]!r}: protocol {f.get('protocol')!r}, not {protocol!r}"
            )
            attrs = f.get("attributes") or {}
            assert isinstance(attrs, Mapping), f"{when} of {span.name[:40]!r}: attributes are not a mapping"
            try:
                event = TransportEvent(
                    kind=str(f.get("kind") or INTERNAL),
                    protocol=str(f.get("protocol") or ""),
                    side=str(f.get("side") or ("server" if span.kind == "SERVER" else "client")),
                    correlation_key=str(f.get("correlation_key") or span.span_id),
                    source=SOURCE_SDK_SPAN,
                    timestamp=1.0,
                    attributes=dict(attrs),
                )
            except ValueError as exc:
                raise AssertionError(f"{when} of {span.name[:40]!r} does not make an event: {exc}") from exc
            assert event.kind in TRANSPORT_KINDS and event.side in SIDES
            if span.span_id:
                assert event.correlation_key, f"{when} of {span.name[:40]!r}: the event has no correlation key"
    assert emitted, "it declares an SDK scope and emitted no event for any span of it, at start or at end"


@invariant("TC-04", "A span is announced once: it is never emitted at its start and again at its end.")
def _once(s: TransportClassifierSubject) -> None:
    p = s.make()
    for span in spans(p):
        start, end = _decide(p, span)
        assert not (isinstance(start, Emit) and isinstance(end, Emit)), (
            f"{span.name[:40]!r}: emitted at start and at end, two events for one span"
        )


@invariant("TC-05", "What it declares is well formed and constant: protocol, scopes, SDK range, mapped names, aliases.")
def _declarations(s: TransportClassifierSubject) -> None:
    from packaging.specifiers import InvalidSpecifier, SpecifierSet

    p = s.make()
    assert isinstance(getattr(p, "protocol", None), str) and p.protocol.strip(), "the protocol is not a name"
    for what in ("scope_names", "mapped_span_names"):
        got = getattr(p, what)()
        assert isinstance(got, tuple) and all(isinstance(x, str) and x for x in got), (
            f"{what}() is not a tuple of names: {got!r}"
        )
        assert len(set(got)) == len(got), f"{what}() repeats a name"
    try:
        SpecifierSet(p.supported_sdk_range())
    except (InvalidSpecifier, TypeError) as exc:
        raise AssertionError(f"supported_sdk_range() {p.supported_sdk_range()!r} is not a version specifier") from exc
    table = p.aliases()
    assert isinstance(table, AliasTable), f"aliases() is a {type(table).__name__}, not an AliasTable"
    for kind, alias in table.events.items():
        assert kind in TRANSPORT_KINDS, f"aliases() maps {kind!r}, which is no native kind"
        assert isinstance(alias, Alias) and isinstance(alias.event, str) and alias.event, f"{kind}: no event name"
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in alias.attributes.items()), (
            f"{kind}: attribute map"
        )
    q = s.make()
    for what in ("scope_names", "mapped_span_names", "supported_sdk_range", "aliases"):
        assert getattr(p, what)() == getattr(q, what)() == getattr(p, what)(), f"{what}() is not constant"


@invariant("TC-06", "A span of a scope it does not own is never claimed: no Emit for it.")
def _own_scope(s: TransportClassifierSubject) -> None:
    p = s.make()
    owned = set(p.scope_names())
    for span in spans(p):
        if span.scope_name in owned:
            continue
        for when, decision in zip(("start", "end"), _decide(p, span), strict=True):
            assert not isinstance(decision, Emit), (
                f"{when} of {span.name[:40]!r} from scope {span.scope_name!r}, which it does not own, is emitted"
            )


@invariant(
    "TC-07",
    "Each alias renames attributes a native event can carry (not the identity fields the hooks lift out of them) to "
    "distinct names, under an event name of its own protocol that no other alias shares.",
)
def _aliases_match_events(s: TransportClassifierSubject) -> None:
    p = s.make()
    table = p.aliases()
    # The hooks build a TransportEvent and take these names out of the attributes they were given, into its own
    # fields: ``attributes``, the only place an alias reads a native value from, never holds them.
    lifted = {"session_id", "agent_id", "call_id", "run_id", "mas_id"}
    seen: dict[str, str] = {}
    for kind, alias in table.events.items():
        assert alias.event.startswith(f"{p.protocol}."), (
            f"{kind}: the event {alias.event!r} is not under the protocol name {p.protocol!r}"
        )
        assert alias.event not in seen, f"{kind} and {seen.get(alias.event)} are both exported as {alias.event!r}"
        seen[alias.event] = kind
        dead = sorted(k for k in alias.attributes if k in lifted)
        assert not dead, (
            f"{kind}: {dead} are identity fields of the event, never in its attributes: the alias can not read them"
        )
        assert all(k.strip() and v.strip() for k, v in alias.attributes.items()), f"{kind}: a blank attribute name"
        exported = list(alias.attributes.values())
        assert len(set(exported)) == len(exported), f"{kind}: two attributes are exported as one name: {exported}"


class _Intake:
    """The real telemetry intake over one classifier, with a sink that keeps the events it makes."""

    def __init__(self, classifier: Any) -> None:
        from threading import Lock

        from mas.library.telemetry.transport import warnings as warn
        from mas.library.telemetry.transport.intake import IntakeConfig, _Processor
        from mas.library.telemetry.transport.registry import ClassifierSet
        from mas.runtime.transport.config import ProtocolTransportConfig, TransportObservabilityConfig
        from mas.runtime.transport.emit import bind_config, bind_sink
        from mas.runtime.transport.emit import reset as reset_bus

        self.warn, self.reset_bus = warn, reset_bus
        reset_bus()
        warn.reset()
        bind_config(
            TransportObservabilityConfig(present=True, defaults=ProtocolTransportConfig(internals=True, sdk_spans=True))
        )
        self.events: list[TransportEvent] = []
        events = self.events

        class Sink:
            def emit(self, event: TransportEvent) -> None:
                events.append(event)

        bind_sink(Sink())
        self.processor = _Processor(ClassifierSet(classifiers=(classifier,)), IntakeConfig(), {}, Lock())
        self.cid = type(classifier).__name__

    def span(self, name: str, scope: str, attributes: Mapping[str, Any] | None = None, kind: str = "INTERNAL") -> Any:
        class Scope:
            version = ""

            def __init__(self, scope_name: str) -> None:
                self.name = scope_name

        class Ctx:
            span_id = 1
            trace_id = 1

        class Status:
            status_code = None

        class Span:
            parent = None
            status = Status()
            start_time = 1_000_000_000
            end_time = 2_000_000_000

            def get_span_context(self) -> Any:
                return Ctx()

        span = Span()
        span.name = name
        span.attributes = dict(attributes or {})
        span.kind = type("K", (), {"name": kind})()
        span.instrumentation_scope = Scope(scope)
        return span

    def run(self, name: str, scope: str, attributes: Mapping[str, Any] | None = None) -> None:
        span = self.span(name, scope, attributes)
        self.processor.on_start(span)
        self.processor.on_end(span)

    def close(self) -> None:
        self.reset_bus()
        self.warn.reset()


@invariant(
    "TC-08",
    "Every span name it maps is one it claims (not an unknown span) and intake sees as seen: all its mapped names "
    "seen give no warning at shutdown, and spans of its scope under other names (the SDK renamed them) give one.",
)
def _mapped_names_seen(s: TransportClassifierSubject) -> None:
    p = s.make()
    scopes, mapped = p.scope_names(), p.mapped_span_names()
    assert scopes, f"it maps {len(mapped)} span name(s) and owns no SDK scope to see them in"
    for name in mapped:
        for attrs in ATTRIBUTES[:3]:
            span = SpanView(name=name, scope_name=scopes[0], kind="CLIENT", attributes=attrs, span_id="0a0b0c")
            assert not isinstance(p.classify_end(span), Passthrough), (
                f"the mapped span name {name[:50]!r} is answered as an unknown span"
            )
    intake = _Intake(p)
    try:
        for name in mapped:
            intake.run(name, scopes[0])
        intake.processor.shutdown()
        assert intake.warn.count("expected_name", intake.cid) == 0, "all its mapped names were seen, yet intake warned"
        intake.warn.reset()
        for i in range(3):
            intake.processor._seen.clear()
            intake.run(f"renamed-by-the-sdk-{i}", scopes[0])
        intake.processor.shutdown()
        assert intake.warn.count("expected_name", intake.cid) >= 1, (
            "none of its mapped names was seen in its scope, and intake did not warn the names changed"
        )
    finally:
        intake.close()


@invariant(
    "TC-09",
    "A call the hooks already report gives one event: a classifier that declares `hooked_spans` (spans of calls the "
    "hooks report) drops each of them at start and at end, and intake makes no event from them.",
)
def _hooks_not_doubled(s: TransportClassifierSubject) -> None:
    p = s.make()
    hooked = p.hooked_spans
    scopes = p.scope_names()
    assert scopes, "it declares hooked spans and owns no scope"
    for entry in hooked:
        assert isinstance(entry, Mapping) and entry.get("name"), f"a hooked span declaration is malformed: {entry!r}"
        for kind in KINDS:
            for status in ("OK", "ERROR", ""):
                span = SpanView(
                    name=entry["name"],
                    scope_name=scopes[0],
                    kind=kind,
                    attributes=dict(entry.get("attributes") or {}),
                    span_id="0a0b0c",
                    status=status,
                )
                for when, got in zip(("start", "end"), _decide(p, span), strict=True):
                    assert isinstance(got, Drop), (
                        f"the span {entry['name'][:50]!r} of a call the hooks report is answered "
                        f"{type(got).__name__} at {when}: the call gives a hook event and a span event"
                    )
    intake = _Intake(p)
    try:
        for entry in hooked:
            intake.run(entry["name"], scopes[0], entry.get("attributes"))
        assert not intake.events, f"intake made {len(intake.events)} event(s) from spans the hooks already report"
    finally:
        intake.close()


def run_invariants(
    subject: TransportClassifierSubject, only: list[str] | None = None
) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("transport_classifier", declared(subject)))


class TransportClassifierConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> TransportClassifierSubject:
        return TransportClassifierSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        why = Applies("transport_classifier", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
