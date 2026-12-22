#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``sink_dispatcher``: how the operator hands each transition to the observability sinks of a run.

The operator records what crosses a boundary and gives it to the dispatcher; the dispatcher gives it to every sink
(``on_transition``). Before ``start`` it delivers on the calling thread. After ``start`` each sink has its own bounded
queue and its own worker, so a slow sink waits alone. A queue that is full follows ``overflow``: ``drop_oldest`` (the
default) drops the oldest item and counts it, ``block`` makes the producer wait, ``fail`` raises :class:`SinkOverflow`.
A sink that raises is isolated and counted, and a sink that takes more than ``timeout_s`` (off by default) is counted
and left behind. A limit is never silent: ``stats`` says what each sink received, lost and failed on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, runtime_checkable

PLUGIN_TYPE = "sink_dispatcher"

OVERFLOW = ("drop_oldest", "block", "fail")

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "capacity": {"type": "integer", "minimum": 1},
        "overflow": {"enum": list(OVERFLOW)},
        "timeout_s": {"type": ["number", "null"], "exclusiveMinimum": 0},
    },
}


class SinkOverflow(Exception):
    """A sink's queue is full and ``overflow`` is ``fail``."""


@dataclass
class SinkStats:
    """What one sink got: ``delivered``, ``dropped`` (never delivered: its queue was full), ``failed`` (it raised) and
    ``timed_out`` (it took more than ``timeout_s``)."""

    delivered: int = 0
    dropped: int = 0
    failed: int = 0
    timed_out: int = 0


@runtime_checkable
class SinkDispatcher(Protocol):
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]

    def add(self, sink: object) -> None:
        """Deliver to ``sink`` from now on. The same sink twice is one sink."""
        ...

    def remove(self, sink: object) -> None:
        """Deliver what ``sink`` is owed, then stop delivering to it. A sink that is not there is ignored."""
        ...

    def start(self) -> None:
        """Deliver on one worker per sink instead of the calling thread."""
        ...

    def submit(self, transition: Any) -> None:
        """Hand ``transition`` to every sink, in submission order for each sink."""
        ...

    def drain(self) -> None:
        """Return when every sink has been given everything submitted before the call."""
        ...

    def close(self) -> None:
        """Drain, then stop the workers. Repeating it is harmless."""
        ...

    def stats(self) -> dict[str, SinkStats]:
        """Counters by sink name, a copy."""
        ...

    def __len__(self) -> int: ...


class NoSinkDispatcher(Exception):
    """No ``sink_dispatcher`` plugin is installed."""


def new_sink_dispatcher(**params: Any) -> SinkDispatcher:
    """A dispatcher of the default ``sink_dispatcher`` plugin of the registry, with ``params`` (``PARAMS_SCHEMA``)."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    name = registry.default_for(PLUGIN_TYPE)
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        raise NoSinkDispatcher(
            f"no {PLUGIN_TYPE} plugin is installed (default {name!r}); install a library that ships one"
        )
    return variant.load_class()(**params)
