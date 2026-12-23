#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Say so while a call takes long: one callback after a delay, then again at an interval.

Used by pacing layers for a call that waits for a slot and for one that runs long. No thread: a task on the
call's own loop, cancelled when the block exits.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager


@asynccontextmanager
async def watching(after_s: float, every_s: float, notify: Callable[[float], None]) -> AsyncIterator[None]:
    """Call ``notify(elapsed_s)`` after ``after_s``, then every ``every_s``; off when ``after_s <= 0``."""
    if after_s <= 0:
        yield
        return
    began = time.monotonic()

    async def _watch() -> None:
        await asyncio.sleep(after_s)
        while True:
            notify(time.monotonic() - began)
            await asyncio.sleep(max(0.01, every_s))

    task = asyncio.create_task(_watch())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
