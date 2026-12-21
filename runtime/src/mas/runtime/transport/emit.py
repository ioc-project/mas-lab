#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The process-wide transport event bus: protocol plugins emit, sinks subscribe.

Why this stays in the runtime: protocol plugins (``library-ioa``), the inbox host (``library-standard``), the span
intake and the otel sink (``library-telemetry``) and the native sink meet on one bus, and none of them may import
another. The bus is the rendezvous, nothing more.

Which events reach the sinks is the table ``transport_filter`` (``machines/specs``); the bus holds the facts (the
config of the event's protocol, the kind and the source of the event) and delivers what the table says.
A sink that raises is counted and skipped (:func:`dropped_count`); it never reaches the emitter.
No OpenTelemetry import. With transport observability off no config is bound, so an emit is a table step that drops.
"""

from __future__ import annotations

import secrets
from dataclasses import replace
from threading import Lock
from typing import Protocol as TypingProtocol

from mas.runtime.contracts.agent_comm import (
    current_send_traceparent,
    current_span,
    current_trace,
    span_of,
    trace_of,
)
from mas.runtime.machines import spec as _machines
from mas.runtime.schema.transport import (
    DISCOVERY,
    ERROR,
    INTERNAL,
    MESSAGE_COMPLETED,
    MESSAGE_RECEIVED,
    MESSAGE_SENT,
    SESSION,
    SOURCE_HOOK,
    TransportEvent,
)
from mas.runtime.transport.config import (
    DISABLED,
    ProtocolTransportConfig,
    TransportObservabilityConfig,
)

_FILTER = _machines.load("transport_filter")

# The family of each kind, as the table reads it: what a ``hooks`` switch governs, what ``internals`` governs.
_FAMILY = {
    MESSAGE_SENT: "traffic",
    MESSAGE_RECEIVED: "traffic",
    MESSAGE_COMPLETED: "traffic",
    ERROR: "traffic",
    DISCOVERY: "traffic",
    SESSION: "inner",
    INTERNAL: "inner",
}


class TransportSink(TypingProtocol):
    def emit(self, event: TransportEvent) -> None: ...


_lock = Lock()
_config = TransportObservabilityConfig()
_enabled = False  # any_enabled() of the bound config, kept so an emit does not walk the protocols
_sinks: list[TransportSink] = []
_dropped = 0


def bind_config(config: TransportObservabilityConfig | None) -> None:
    """Install the process config. ``None`` or ``present=False`` turns the bus off."""
    global _config, _enabled
    with _lock:
        _config = config or TransportObservabilityConfig()
        _enabled = _config.any_enabled()


def bind_sink(sink: TransportSink | None) -> None:
    """Subscribe a sink (once). ``None`` is ignored. Off still accepts a bind: nothing is delivered."""
    if sink is None:
        return
    with _lock:
        if all(existing is not sink for existing in _sinks):
            _sinks.append(sink)


def unbind_sink(sink: TransportSink) -> None:
    with _lock:
        _sinks[:] = [existing for existing in _sinks if existing is not sink]


def bound_sinks() -> tuple[TransportSink, ...]:
    """The subscribed sinks, in the order they were bound."""
    with _lock:
        return tuple(_sinks)


def reset() -> None:
    """Tests: drop config, sinks, and the overflow counter."""
    global _config, _enabled, _dropped
    with _lock:
        _config = TransportObservabilityConfig()
        _enabled = False
        _dropped = 0
        _sinks.clear()


def protocol_config(name: str) -> ProtocolTransportConfig:
    """The switches of one protocol; all off when the bus is off or the protocol is."""
    if not _enabled:
        return DISABLED
    cfg = _config.for_protocol(name)
    return cfg if cfg.enabled else DISABLED


def is_enabled() -> bool:
    return _enabled


def dropped_count() -> int:
    return _dropped


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def _delivers(event: TransportEvent) -> bool:
    cfg = protocol_config(event.protocol)
    state = (
        _yes(cfg.enabled),
        "hook" if event.source == SOURCE_HOOK else "sdk",
        _yes(cfg.hooks),
        _yes(cfg.internals),
        _FAMILY[event.kind],
    )
    return _machines.step(_FILTER, state, "emit")[1] == "deliver"


def with_provenance(event: TransportEvent) -> TransportEvent:
    """The event with the ids that tie it to the one that caused it (``trace_id``, ``span_id``, ``parent_span_id``).

    A send is the span its stack stamped on the message (``span_id``), caused by the span of the turn it is made in
    (``parent_span_id``). Any other event of a hop names, as its cause, the span the message arrived with (a
    ``traceparent`` its emitter read off the wire), else that of the turn it is in. Ids an emitter set stay. An
    event that belongs to no trace is left as it was."""
    attrs = dict(event.attributes)
    wire = str(attrs.get("traceparent") or "")
    trace = str(attrs.get("trace_id") or "") or trace_of(wire) or current_trace()
    if not trace:
        return event
    attrs["trace_id"] = trace
    if event.kind == MESSAGE_SENT:
        sent = current_send_traceparent() or wire
        cause = current_span()
        span = str(attrs.get("span_id") or "") or span_of(sent)
        if not span or span == cause:  # a link that forwards the sender's own span: this send is a span of its own
            span = secrets.token_hex(8)
        if cause:
            attrs.setdefault("parent_span_id", cause)
    else:
        span = str(attrs.get("span_id") or "") or secrets.token_hex(8)
        cause = span_of(wire) or current_span()
        if cause and cause != span:
            attrs.setdefault("parent_span_id", cause)
    attrs["span_id"] = span
    return replace(event, attributes=attrs)


def emit_transport(event: TransportEvent) -> None:
    """Hand one event to the bound sinks when ``transport_filter`` lets it through."""
    global _dropped
    if not _delivers(event):
        return
    provenanced = with_provenance(event)
    with _lock:
        sinks = list(_sinks)
    for sink in sinks:
        try:
            sink.emit(provenanced)
        except Exception:
            with _lock:
                _dropped += 1


__all__ = [
    "TransportSink",
    "bind_config",
    "bind_sink",
    "bound_sinks",
    "dropped_count",
    "emit_transport",
    "is_enabled",
    "protocol_config",
    "reset",
    "unbind_sink",
    "with_provenance",
]
