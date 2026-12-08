#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Native events → OTel spans conversion.

The inverse of ``library-kg``'s OTel→KG normalisation.  This subpackage takes
MAS native ``events.jsonl`` records and produces OTel spans.

Public API
----------
``MasOtelConverter``          — stateful live/replay converter (needs the SDK)
``replay_events_file``        — batch: events.jsonl → otel_sdk_spans.jsonl
``JSONLineFileSpanExporter``  — OTel SpanExporter writing one JSON line per span
``ExportLayers``              — layer toggles (structure/execution/semantic/…)
``register``                  — decorator to add a handler for a new event kind
``build_handler_table``       — assemble the full kind → handler dispatch table
``registered_kinds``          — list every event kind with a handler

Extending
---------
See :mod:`mas.library.telemetry.conversion.mappings` — add a handler in the
matching category module and decorate it with ``@register(<kind>)``.  Nothing in
the converter needs to change.
"""

from importlib import import_module as _import_module

from mas.library.telemetry.conversion.layers import (
    ExportLayers,
    parse_export_layers,
    should_export_event,
)

# Names whose module needs the OpenTelemetry SDK or the observe SDK are imported on first use, so importing
# this package (the lab CLI does, to register its commands) loads neither.
_LAZY = {
    "OTEL_AVAILABLE": "exporter",
    "JSONLineFileSpanExporter": "exporter",
    "MasOtelConverter": "converter",
    "replay_events_file": "replay",
    "create_otel_export": "session",
    "OtelExport": "session",
    "build_handler_table": "mappings.base",
    "register": "mappings.base",
    "registered_kinds": "mappings.base",
}

__all__ = [
    "MasOtelConverter",
    "replay_events_file",
    "create_otel_export",
    "OtelExport",
    "JSONLineFileSpanExporter",
    "OTEL_AVAILABLE",
    "ExportLayers",
    "parse_export_layers",
    "should_export_event",
    "register",
    "build_handler_table",
    "registered_kinds",
]


def __getattr__(name: str):  # pragma: no cover - lazy import guard
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(_import_module(f"{__name__}.{module}"), name)
    globals()[name] = value
    return value
