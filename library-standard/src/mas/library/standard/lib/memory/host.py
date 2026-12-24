#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The open memories of one agent session: one door to every named memory, whatever its backend.

A backend instance is cheap and keeps no state of its own that the store does not have (the memory kit checks that a
new instance on the same store finds every acknowledged write). The host therefore chooses how long an instance lives:

``lifetime: session`` (default)
    One instance per memory, opened on first use and closed with the session. A network client or a database
    connection is made once. A lock serializes calls on one memory, so a backend need not be thread-safe.
``lifetime: call``
    An instance for each operation, closed after it. Nothing stays open between calls; a backend that holds a
    connection or a lease the service ends can be used this way.
"""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Iterable, Mapping
from typing import Any

from mas.library.standard.lib.memory.entries import MemoryEntry
from mas.runtime.contracts.memory_contract import MemoryContract
from mas.runtime.registry.memory_stores import open_memory

logger = logging.getLogger(__name__)

MEMORY_TYPE = "semantic"


def _error(message: str) -> dict[str, Any]:
    return {"status": "error", "error": message}


class MemoryHost:
    """Reads and writes the memories named in ``entries``. Closes what it opened."""

    def __init__(self, entries: Mapping[str, MemoryEntry]) -> None:
        self.entries = dict(entries)
        self._open: dict[str, MemoryContract] = {}
        self._locks = {name: threading.Lock() for name in self.entries}
        # a host dropped without close() (the context source hears no session end) still closes what it opened
        weakref.finalize(self, _close_all, self._open)

    def _entry(self, name: str) -> MemoryEntry | None:
        return self.entries.get(name)

    def _run(self, name: str, operation: Any) -> dict[str, Any]:
        entry = self._entry(name)
        if entry is None:
            return _error(f"no memory named {name!r}; this agent has {', '.join(sorted(self.entries)) or 'none'}")
        with self._locks[name]:
            try:
                backend = self._open.get(name) if entry.lifetime == "session" else None
                if backend is None:
                    backend = open_memory(entry.binding)
                    if entry.lifetime == "session":
                        self._open[name] = backend
                try:
                    return operation(backend)
                finally:
                    if entry.lifetime == "call":
                        _close(backend)
            except Exception as exc:  # a backend that raises is answered with a status, like one that returns it
                logger.warning("memory %r: %s", name, exc)
                if isinstance(exc, (ValueError, TypeError)):  # a wrong setting: the user must read why
                    return _error(f"memory {name!r} failed: {type(exc).__name__}: {exc}")
                return _error(f"memory {name!r} failed: {type(exc).__name__}")

    def read(self, name: str, query: Mapping[str, Any]) -> dict[str, Any]:
        return self._run(name, lambda backend: backend.read_memory(MEMORY_TYPE, dict(query)))

    def write(self, name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._run(name, lambda backend: backend.write_memory(MEMORY_TYPE, dict(payload)))

    def delete(self, name: str, key: str) -> dict[str, Any]:
        def run(backend: MemoryContract) -> dict[str, Any]:
            try:
                return backend.delete_memory(MEMORY_TYPE, key)
            except NotImplementedError:
                return _error(f"memory {name!r} cannot delete: its backend has no delete_memory()")

        return self._run(name, run)

    def write_many(self, name: str, payloads: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        """Write a batch (seeds). A backend with ``write_many`` takes it whole; any other gets one write each. The first
        refusal stops the batch and is returned."""
        rows = [dict(p) for p in payloads]

        def run(backend: MemoryContract) -> dict[str, Any]:
            many = getattr(backend, "write_many", None)
            if callable(many):
                answer = many(rows)
                return dict(answer) if isinstance(answer, Mapping) else {"status": "ok", "count": len(rows)}
            for row in rows:
                answer = backend.write_memory(MEMORY_TYPE, row)
                if isinstance(answer, Mapping) and answer.get("status") == "error":
                    return {**answer, "error": f"{row.get('key', '')!r}: {answer.get('error', 'refused')}"}
            return {"status": "ok", "count": len(rows)}

        return self._run(name, run)

    def close(self) -> None:
        for name, backend in list(self._open.items()):
            with self._locks[name]:
                _close(backend)
        self._open.clear()


def _close(backend: MemoryContract) -> None:
    close = getattr(backend, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            logger.warning("memory close failed: %s", exc)


def _close_all(opened: dict[str, MemoryContract]) -> None:
    for backend in list(opened.values()):
        _close(backend)
    opened.clear()
