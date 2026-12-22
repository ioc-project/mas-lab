#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-CLOCK: the one place the runtime reads the time, waits, or draws a fresh id or a jitter; nothing that decides does.

A table that retries or paces says ``wait`` and takes the ``tick`` that comes back: how long, and the waiting itself,
are this module's. ``stamp``, ``wall`` and ``fresh_id`` mark the records the driver makes; ``monotonic`` reads the clock
a deadline is measured on; ``sleep`` and ``asleep`` wait (the second for an event loop); ``jitter`` spreads a delay.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import Awaitable
from datetime import datetime, timezone


def stamp() -> tuple[float, str]:
    """``(monotonic seconds, UTC wall time to the millisecond)`` of the record being made."""
    return time.perf_counter(), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def wall() -> float:
    """Seconds since the epoch: the wall time a pattern keeps in its data (a run restored elsewhere goes on from it)."""
    return time.time()


def fresh_id() -> str:
    return str(uuid.uuid4())


def monotonic() -> float:
    """Seconds on the clock deadlines are measured on."""
    return time.monotonic()


def sleep(seconds: float) -> None:
    """Wait ``seconds`` (the tick of the table is fed when this returns)."""
    time.sleep(seconds)


def asleep(seconds: float) -> Awaitable[None]:
    """Wait ``seconds`` without blocking the event loop."""
    return asyncio.sleep(seconds)


def jitter(delay: float, fraction: float = 0.25) -> float:
    """``delay`` plus up to ``fraction`` of it, drawn at random."""
    return delay + random.uniform(0.0, delay * fraction)
