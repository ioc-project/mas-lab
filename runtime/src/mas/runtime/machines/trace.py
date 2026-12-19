#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""See every step of every machine: one event for each step taken from a spec.

Off by default. The ``engine.machine_events`` setting of the RuntimeEngine spec (``true``, or the names of the machines)
installs a listener on the engine (``spec.set_observer``) when a kernel is built; tests and tools call
:func:`set_trace`. With it off the engine pays one global read per step and builds nothing.

A step is the event ``machine_step``::

    {"event": "machine_step", "machine": "activation", "input": "delegate",
     "before": {"turns": 1, "open": 0}, "after": {"turns": 1, "open": 1}, "out": "wait", "accepted": true,
     "cause": "UserInputReceived"}

It is value-free like ``api_refused``: only the variables of the machine (phases, counters, flags) and the names of its
inputs and outputs, never the text of a message, an argument or a result. ``cause`` is what the host was handling when
it took the step (the kernel's event, the host's call), empty when the caller says nothing; :func:`caused_by` sets it.

The event goes through the path every other event takes (:func:`mas.runtime.boundary.obs.event_stream.publish_event`
and the pipeline channel), so it reaches ``events.jsonl`` and the trace exporters.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from mas.runtime.machines import spec as _spec

logger = logging.getLogger(__name__)

EVENT = "machine_step"
_cause: contextvars.ContextVar[str] = contextvars.ContextVar("machine_step_cause", default="")
_probing: contextvars.ContextVar[bool] = contextvars.ContextVar("machine_step_probing", default=False)
_names: frozenset[str] | None = None  # the machines observed; None: all of them (while a listener is installed)
_sink: Callable[[dict[str, Any]], None] | None = None  # tests and tools may take the events themselves


@contextmanager
def caused_by(name: str) -> Iterator[None]:
    """Say what the steps taken inside are for (a kernel event, a host call); read only when tracing is on."""
    token = _cause.set(name)
    try:
        yield
    finally:
        _cause.reset(token)


@contextmanager
def probing() -> Iterator[None]:
    """Questions put to a machine ("would this input explain that move?") are not steps: nothing is observed."""
    token = _probing.set(True)
    try:
        yield
    finally:
        _probing.reset(token)


def observe(machine: Any, inp: str, before: tuple, after: tuple, out: Any, accepted: bool = True) -> None:
    """Report a step found by probing (the one that really happened) as the one event it is."""
    if _spec._observer is not None:
        _listen(machine, inp, before, after, out, accepted, force=True)


def event_of(machine: Any, inp: str, before: tuple, after: tuple, out: Any, accepted: bool) -> dict[str, Any]:
    names = [v.name for v in machine.vars]
    return {
        "event": EVENT,
        "machine": machine.name,
        "input": inp,
        "before": dict(zip(names, before, strict=True)),
        "after": dict(zip(names, after, strict=True)),
        "out": str(out),
        "accepted": accepted,
        "cause": _cause.get(),
    }


def _emit(event: dict[str, Any]) -> None:
    if _sink is not None:
        _sink(event)
        return
    from mas.runtime.boundary.obs.event_stream import emit_to_channel, publish_event

    publish_event(event)
    emit_to_channel(event)


def _listen(machine: Any, inp: str, before: tuple, after: tuple, out: Any, accepted: bool, force: bool = False) -> None:
    if _probing.get() and not force:
        return
    if _names is not None and machine.name not in _names:
        return
    try:
        _emit(event_of(machine, inp, before, after, out, accepted))
    except Exception:  # noqa: BLE001  (a step is taken even when its event cannot be written)
        logger.debug("machine_step event could not be written", exc_info=True)


def enabled() -> bool:
    return _spec._observer is _listen


def set_trace(
    on: bool | Iterable[str] | None, sink: Callable[[dict[str, Any]], None] | None = None
) -> bool | frozenset[str] | None:
    """Turn step events on (``True``: every machine; names: those machines) or off (``False`` or ``None``).
    ``sink`` takes the events instead of the event stream. Returns the old setting, to put back."""
    global _names, _sink
    old = (True if _names is None else _names) if enabled() else None
    if on is None or on is False:
        _names, _sink = None, None
        _spec.set_observer(None)
    else:
        _names, _sink = (None if on is True else frozenset(on)), sink
        _spec.set_observer(_listen)
    return old


def enable(names: bool | Iterable[str]) -> None:
    """What the ``engine.machine_events`` setting of a spec does when a kernel is built: the machines named (or all)
    are added to those already observed in this process."""
    global _names
    if names is False:
        return
    if names is True:
        _names = None
    else:
        add = frozenset(names)
        if not add or (enabled() and _names is None):
            return
        _names = (_names or frozenset()) | add
    _spec.set_observer(_listen)
