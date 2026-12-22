#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Event emission — terminating protocol (stdout, file)."""

from __future__ import annotations

import json
import logging
import sys
from typing import Protocol, runtime_checkable

from mas.library.standard.lib.observability.trace_io import DEFAULT_LEVEL, TraceWriter

_log = logging.getLogger(__name__)


def envelope_only_kind(kind: str) -> bool:
    """True for envelope kinds that must not land in ``events.jsonl``."""
    text = str(kind or "")
    return text.startswith(("run.", "artifact.", "control.", "scope.")) or text == "metric"


@runtime_checkable
class EventEmitter(Protocol):
    """Ctl termination: persist or stream serialized event records."""

    def emit(self, record: dict) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


class JsonlFileEmitter:
    """Append native records to ``events.jsonl``. Truncates once, when the emitter is created.

    Records are written by a :class:`mas.library.standard.lib.observability.trace_io.TraceWriter`: large values
    once, zstd by default (``compression="none"`` for plain text). ``close`` flushes
    and releases the file; an ``emit`` after ``close`` raises. ``max_bytes`` caps the file on disk (no cap by
    default): see :class:`mas.library.standard.lib.observability.trace_io.TraceWriter`.
    """

    def __init__(
        self, path, *, compression: str = "zstd", level: int = DEFAULT_LEVEL, max_bytes: int | None = None
    ) -> None:
        self._writer = TraceWriter(path, compression=compression, level=level, max_bytes=max_bytes)

    def emit(self, record: dict) -> None:
        if not envelope_only_kind(str(record.get("kind") or "")):
            self._writer.write(record)

    def flush(self) -> None:
        self._writer.flush()

    def close(self) -> None:
        self._writer.close()

    @property
    def path(self):
        return self._writer.path


class StdoutJsonlEmitter:
    """Emit JSONL lines on stdout or stderr (terminating protocol — ctl-owned)."""

    def __init__(self, *, stream=None) -> None:
        self._stream = stream or sys.stderr

    def emit(self, record: dict) -> None:
        self._stream.write(json.dumps(record, default=str) + "\n")
        self._stream.flush()

    def flush(self) -> None:
        self._stream.flush()

    def close(self) -> None:
        pass


class NullEmitter:
    def emit(self, record: dict) -> None:
        pass

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


class FanOutEmitter:
    """Hand each record to every emitter.

    An emitter that fails does not stop the others while at least one other still works: the failure is counted
    and logged. When every emitter failed (always the case with a single one) nothing took the record, so the
    first error is raised to the caller instead of being lost. Each distinct failure (call, emitter type, error
    type and message) is logged at WARNING the first time and at DEBUG after; ``failures`` counts every failed call
    and ``failure_counts`` maps each distinct failure to how often it happened.
    """

    def __init__(self, *emitters: EventEmitter) -> None:
        self._emitters = emitters
        self.failures = 0  # how many calls of an emitter raised
        self.failure_counts: dict[str, int] = {}

    def _each(self, action: str, *args: object) -> None:
        errors: list[Exception] = []
        for e in self._emitters:
            try:
                getattr(e, action)(*args)
            except Exception as exc:
                errors.append(exc)
                self.failures += 1
                key = f"{action} of {type(e).__name__}: {type(exc).__name__}: {exc}"
                seen = self.failure_counts.get(key, 0)
                self.failure_counts[key] = seen + 1
                # a failure not seen before loudly, then quietly: a full disk fails every record the same way
                (_log.debug if seen else _log.warning)(
                    "%s failed (%d failure(s) so far)%s",
                    key,
                    self.failures,
                    "" if len(errors) < len(self._emitters) else "; no emitter took the record",
                    exc_info=True,
                )
        if errors and len(errors) == len(self._emitters):
            raise errors[0]

    def emit(self, record: dict) -> None:
        self._each("emit", record)

    def flush(self) -> None:
        self._each("flush")

    def close(self) -> None:
        self._each("close")
