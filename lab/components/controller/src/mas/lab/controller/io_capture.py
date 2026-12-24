#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Capture the stdout/stderr and log lines of one worker thread into its WorkerRecord.

Jobs share the daemon's process, so ``sys.stdout`` is one object for all of them. It is replaced once by a router
that writes to the record of the job in the current context (a ContextVar, as the threads and tasks a job starts
inherit it) and to the real stream for everything else. Two jobs at once never see each other's output.
"""

from __future__ import annotations

import logging
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mas.lab.controller.worker_model import WorkerRecord

_RECORD: ContextVar["WorkerRecord | None"] = ContextVar("mas_worker_record", default=None)
_LOCK = threading.Lock()
_ACTIVE = 0
_REAL: tuple = (None, None)


class _Router:
    """A stream that writes into the current job's record, else into the stream it replaced."""

    def __init__(self, real, attr: str) -> None:
        self._real = real
        self._attr = attr

    def write(self, text: str) -> int:
        record = _RECORD.get()
        if record is None:
            return self._real.write(text)
        if text:
            getattr(record, f"append_{self._attr}_chunk")(text)
        return len(text)

    def flush(self) -> None:
        if _RECORD.get() is None:
            self._real.flush()

    def isatty(self) -> bool:
        return False if _RECORD.get() is not None else self._real.isatty()

    def __getattr__(self, name: str):
        return getattr(self._real, name)


class _RecordHandler(logging.Handler):
    """Writes the log lines of the job in this context into its record's stderr."""

    def __init__(self, record: "WorkerRecord") -> None:
        super().__init__(logging.NOTSET)
        self._mine = record
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, log: logging.LogRecord) -> None:
        if _RECORD.get() is self._mine:
            self._mine.append_stderr_chunk(self.format(log) + "\n")


@contextmanager
def capture_worker_io(record: "WorkerRecord"):
    """Route this context's stdout/stderr and logging into the worker record.

    Logging handlers are bound when the daemon starts (often to daemon.log), so replacing sys.stderr alone does
    not move ``logger.error`` into the stream the CLI polls: a handler that filters on this job does.
    """
    global _ACTIVE, _REAL
    with _LOCK:
        if _ACTIVE == 0:
            _REAL = (sys.stdout, sys.stderr)
            sys.stdout, sys.stderr = _Router(sys.stdout, "stdout"), _Router(sys.stderr, "stderr")  # type: ignore[assignment]
        _ACTIVE += 1
    token = _RECORD.set(record)
    handler = _RecordHandler(record)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield
    finally:
        root.removeHandler(handler)
        handler.close()
        _RECORD.reset(token)
        with _LOCK:
            _ACTIVE -= 1
            if _ACTIVE == 0:
                sys.stdout, sys.stderr = _REAL
