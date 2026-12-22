#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SinkSet: the standard ``sink_dispatcher``. One bounded queue and one worker per sink."""

from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any, ClassVar

from mas.runtime.aio import new_thread
from mas.runtime.contracts.events import get_event_stream, set_event_stream
from mas.runtime.contracts.hooks import hook
from mas.runtime.contracts.sink_dispatcher import OVERFLOW, PARAMS_SCHEMA, SinkOverflow, SinkStats

_logger = logging.getLogger(__name__)

_JOIN_S = 5.0


class _Lane:
    """One sink, its queue and its worker."""

    def __init__(self, sink: object, name: str) -> None:
        self.sink = sink
        self.name = name
        self.on = hook(sink, "observability", "on_transition")
        self.items: deque[Any] = deque()
        self.cond = threading.Condition()
        self.thread: threading.Thread | None = None
        self.busy = False
        self.stop = False
        self.stats = SinkStats()


class SinkSet:
    PARAMS_SCHEMA: ClassVar = PARAMS_SCHEMA

    def __init__(self, capacity: int = 100_000, overflow: str = "drop_oldest", timeout_s: float | None = None) -> None:
        if capacity < 1:
            raise ValueError(f"capacity must be at least 1, got {capacity}")
        if overflow not in OVERFLOW:
            raise ValueError(f"overflow must be one of {', '.join(OVERFLOW)}, got {overflow!r}")
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError(f"timeout_s must be positive or None, got {timeout_s}")
        self.capacity = capacity
        self.overflow = overflow
        self.timeout_s = timeout_s
        self._lanes: list[_Lane] = []
        self._lock = threading.Lock()
        self._threaded = False

    def __len__(self) -> int:
        return len(self._lanes)

    def add(self, sink: object) -> None:
        with self._lock:
            if any(lane.sink is sink for lane in self._lanes):
                return
            base = str(getattr(sink, "plugin_id", "") or type(sink).__name__)
            taken = {lane.name for lane in self._lanes}
            name, n = base, 1
            while name in taken:
                n += 1
                name = f"{base}#{n}"
            self._lanes = [*self._lanes, _Lane(sink, name)]

    def remove(self, sink: object) -> None:
        lane = next((lane for lane in self._lanes if lane.sink is sink), None)
        if lane is None:
            return
        self._drain(lane)
        self._stop(lane)
        with self._lock:
            self._lanes = [other for other in self._lanes if other is not lane]

    def start(self) -> None:
        self._threaded = True

    def submit(self, transition: Any) -> None:
        full: list[str] = []
        for lane in self._lanes:
            if lane.on is None:
                continue
            if not self._threaded:
                self._deliver(lane, transition)
            elif not self._enqueue(lane, transition):
                full.append(lane.name)
        if full:
            raise SinkOverflow(f"the queue of {', '.join(full)} is full ({self.capacity} items) and overflow is fail")

    def drain(self) -> None:
        for lane in self._lanes:
            self._drain(lane)

    def close(self) -> None:
        for lane in self._lanes:
            self._drain(lane)
            self._stop(lane)

    def stats(self) -> dict[str, SinkStats]:
        return {lane.name: SinkStats(**vars(lane.stats)) for lane in self._lanes}

    def _enqueue(self, lane: _Lane, item: Any) -> bool:
        """Queue ``item``; ``False`` when the queue is full and ``overflow`` is ``fail``."""
        with lane.cond:
            if len(lane.items) >= self.capacity:
                if self.overflow == "fail":
                    lane.stats.dropped += 1
                    return False
                if self.overflow == "drop_oldest":
                    lane.items.popleft()
                    lane.stats.dropped += 1
                else:
                    lane.cond.wait_for(lambda: len(lane.items) < self.capacity)
            lane.items.append(item)
            if lane.thread is None:
                # the worker starts in an empty context: hand it the run's event stream, or what a sink publishes
                # is lost
                lane.thread = new_thread(
                    target=self._work, args=(lane, get_event_stream()), name=f"obs-sink-{lane.name}", daemon=True
                )
                lane.thread.start()
            lane.cond.notify_all()
        return True

    def _work(self, lane: _Lane, stream: Any) -> None:
        set_event_stream(stream)
        while True:
            with lane.cond:
                lane.cond.wait_for(lambda: lane.items or lane.stop)
                if not lane.items:
                    return
                item = lane.items.popleft()
                lane.busy = True
                lane.cond.notify_all()  # room for a producer that blocks
            try:
                self._deliver(lane, item)
            finally:
                with lane.cond:
                    lane.busy = False
                    lane.cond.notify_all()

    def _deliver(self, lane: _Lane, item: Any) -> None:
        try:
            if self.timeout_s is None:
                lane.on(item)
            elif not self._within_timeout(lane, item):
                lane.stats.timed_out += 1
                return
            lane.stats.delivered += 1
        except Exception:
            lane.stats.failed += 1
            _logger.debug("observability sink %s failed", lane.name, exc_info=True)

    def _within_timeout(self, lane: _Lane, item: Any) -> bool:
        """Run the sink's hook on a helper thread and leave it behind when it is not back in ``timeout_s``."""
        outcome: list[BaseException] = []

        def run() -> None:
            try:
                lane.on(item)
            except Exception as exc:
                outcome.append(exc)

        helper = new_thread(target=run, name=f"obs-sink-call-{lane.name}", daemon=True)
        helper.start()
        helper.join(self.timeout_s)
        if helper.is_alive():
            return False
        if outcome:
            raise outcome[0]
        return True

    @staticmethod
    def _drain(lane: _Lane) -> None:
        with lane.cond:
            lane.cond.wait_for(lambda: not lane.items and not lane.busy)

    @staticmethod
    def _stop(lane: _Lane) -> None:
        with lane.cond:
            thread, lane.thread = lane.thread, None
            lane.stop = True
            lane.cond.notify_all()
        if thread is not None:
            thread.join(timeout=_JOIN_S)
        with lane.cond:
            lane.stop = False
