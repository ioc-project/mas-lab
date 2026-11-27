#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Records that are not kernel transitions: one input for every library, delivered to every observability plugin.

A library that has something to report (an identity event, a lab step) hands a plain dict to :func:`publish_record`.
The record goes to the live process stream (UIs, a lab's pipeline channel) and to ``on_record`` of every
observability plugin bound for the run, the way ``ObservabilityOperator`` hands a transition to ``on_transition``.
A plugin needs no knowledge of the library: its base class dumps what it is given.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any

from mas.runtime.boundary.obs.event_stream import publish_event
from mas.runtime.boundary.obs.observability_plugin import ObservabilityPlugin

_logger = logging.getLogger(__name__)

_bound: ContextVar[tuple[ObservabilityPlugin, ...]] = ContextVar("mas_record_plugins", default=())
_bound_process: list[ObservabilityPlugin] = []


def bind_plugin(plugin: ObservabilityPlugin) -> None:
    """Deliver records to ``plugin`` (one run's context, and the process fallback for threads that lost it)."""
    _bound.set((*_bound.get(), plugin))
    _bound_process.append(plugin)


def unbind_plugin(plugin: ObservabilityPlugin) -> None:
    """Undo one :func:`bind_plugin`."""
    current = list(_bound.get())
    if plugin in current:
        current.remove(plugin)
        _bound.set(tuple(current))
    if plugin in _bound_process:
        _bound_process.remove(plugin)


def publish_record(record: dict[str, Any]) -> None:
    """Publish ``record`` on the live stream and deliver it once to each bound observability plugin.

    Plugins bound in this context (one run of a lab) get it alone; with none, every process-wide plugin does.
    """
    publish_event(record)
    seen: list[ObservabilityPlugin] = []
    for plugin in _bound.get() or tuple(_bound_process):
        if any(plugin is done for done in seen):
            continue
        seen.append(plugin)
        try:
            plugin.on_record(record)
        except Exception:
            _logger.debug("observability plugin failed on a record", exc_info=True)
