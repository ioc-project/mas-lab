#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared body of the builtin admission plugins: runs wait at their start until the plugin has room."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from mas.lab.benchmark.execution.roles import reject_unknown_keys


class _Slot:
    def __init__(self) -> None:
        self.status = ""
        self.error = ""

    def report(self, status: str, error: str = "") -> None:
        self.status, self.error = status, error


class GatedAdmission:
    """A run starts when ``room()`` says so. A subclass decides ``room`` and reacts to outcomes.

    The gate is the only place that waits. It wakes as many waiting runs as there is room for when a run
    leaves and when a subclass calls ``wake``; nothing polls.
    """

    plugin_id: str
    PARAMS: frozenset[str] = frozenset()  # the settings it takes
    EXPOSES_IN_FLIGHT = True  # ``in_flight`` is the number of places taken: the testkit checks it returns to zero

    def __init__(self) -> None:
        self.ceiling = 1
        self.in_flight = 0
        self.calls: Callable[[], int] = lambda: 0
        self._changed: asyncio.Condition | None = None

    def validate_params(self, params: dict[str, Any]) -> None:
        reject_unknown_keys(params or {}, set(self.PARAMS), plugin_id=self.plugin_id)

    def start(self, ceiling: int, calls: Callable[[], int]) -> None:
        self.ceiling = max(1, int(ceiling))
        self.calls = calls
        self._changed = asyncio.Condition()

    def room(self) -> int:
        """How many more runs may start now."""
        return self.ceiling - self.in_flight

    def on_start(self) -> None:
        """A run was admitted."""

    def on_outcome(self, status: str, error: str) -> None:
        """A run left, with how it ended (empty when the host reported nothing)."""

    def wake(self) -> None:
        """Wake the waiting runs that now have room. Call it with the gate's lock held."""
        assert self._changed is not None, "start() was not called"
        self._changed.notify(max(1, self.room()))

    @asynccontextmanager
    async def slot(self):
        cond = self._changed
        assert cond is not None, "start() was not called"
        async with cond:
            await cond.wait_for(lambda: self.room() > 0)
            self.in_flight += 1
            try:
                self.on_start()
            except BaseException:
                self.in_flight -= 1
                self.wake()
                raise
        slot = _Slot()
        try:
            yield slot
        finally:
            async with cond:
                self.in_flight -= 1
                self.on_outcome(slot.status, slot.error)
                self.wake()
