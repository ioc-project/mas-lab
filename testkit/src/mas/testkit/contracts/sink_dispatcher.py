#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The sink dispatcher conformance kit (OB-18 to OB-22: the invariants of the observability family about delivery).

A dispatcher hands every transition to every observability sink. It must keep one broken sink from touching the
others (a sink that raises, or hangs past ``timeout_s``), hold each sink's queue to ``capacity`` under the overflow
policy it was given, count everything it did not deliver, keep each sink's order, and deliver everything on ``close``.
Run the kit from the command line, ``mas-ctl verify --plugin sink_dispatcher standard``, or in pytest::

    class TestMyDispatcher(SinkDispatcherConformance):
        plugin_class = MyDispatcher
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()


@dataclass
class SinkDispatcherSubject:
    make: Callable[..., Any]  # takes ``capacity``, ``overflow`` and ``timeout_s`` (each optional)
    name: str


class _Probe:
    """A sink of the kit's own: it keeps what it is given, and can raise, hang or wait for a gate to open."""

    def __init__(self, *, fail: bool = False, gate: threading.Event | None = None, hang_s: float = 0.0) -> None:
        self.seen: list[int] = []
        self.fail = fail
        self.gate = gate
        self.hang_s = hang_s
        self.entered = threading.Event()

    def on_transition(self, event: Any) -> None:
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        if self.hang_s:
            threading.Event().wait(self.hang_s)
        if self.fail:
            raise RuntimeError("this sink is broken")
        self.seen.append(event)


def _held(s: SinkDispatcherSubject, count: int, **params: Any) -> tuple[Any, _Probe, threading.Event]:
    """A started dispatcher and a sink held on item 0 while ``count`` more are submitted behind it."""
    gate = threading.Event()
    d = s.make(**params)
    probe = _Probe(gate=gate)
    d.add(probe)
    d.start()
    d.submit(0)
    assert probe.entered.wait(5), "the sink was never handed the first item"
    for i in range(1, count + 1):
        d.submit(i)
    return d, probe, gate


@invariant(
    "OB-18",
    "A sink that raises or hangs past timeout_s is counted and isolated: the other sinks still get every transition, "
    "in order, and nothing is raised into the run.",
)
def _isolated_sinks(s: SinkDispatcherSubject) -> None:
    for started in (False, True):
        d = s.make(timeout_s=0.2)
        bad, slow, good = _Probe(fail=True), _Probe(hang_s=0.5), _Probe()
        for sink in (bad, slow, good):
            d.add(sink)
        if started:
            d.start()
        for i in range(3):
            d.submit(i)
        d.close()
        where = "started" if started else "inline"
        stats = d.stats()
        assert good.seen == [0, 1, 2], f"{where}: beside a raising and a hanging sink one sink saw {good.seen}"
        assert sorted(v.failed for v in stats.values()) == [0, 0, 3], f"{where}: a raising sink is counted as {stats}"
        timed_out = sorted(v.timed_out for v in stats.values())
        assert timed_out == [0, 0, 3], f"{where}: a hanging sink is counted as {stats}"


@invariant(
    "OB-19",
    "Each sink's queue is bounded by capacity: behind a sink that waits, drop_oldest keeps the newest capacity items, "
    "fail raises SinkOverflow, block holds the producer.",
)
def _bounded(s: SinkDispatcherSubject) -> None:
    from mas.runtime.contracts.sink_dispatcher import SinkOverflow

    d, probe, gate = _held(s, 19, capacity=3, overflow="drop_oldest")
    gate.set()
    d.close()
    assert probe.seen == [0, 17, 18, 19], f"capacity 3 behind a waiting sink kept {probe.seen}"

    d, probe, gate = _held(s, 3, capacity=3, overflow="fail")
    try:
        d.submit(4)
    except SinkOverflow:
        pass
    else:
        raise AssertionError("a full queue with overflow=fail raised nothing")
    finally:
        gate.set()
        d.close()
    assert probe.seen == [0, 1, 2, 3], f"overflow=fail lost or reordered what was queued: {probe.seen}"

    d, probe, gate = _held(s, 3, capacity=3, overflow="block")
    producer = threading.Thread(target=d.submit, args=(4,), daemon=True)
    producer.start()
    producer.join(0.3)
    held = producer.is_alive()
    gate.set()
    producer.join(5)
    d.close()
    assert held, "a full queue with overflow=block did not hold the producer"
    assert probe.seen == [0, 1, 2, 3, 4], f"overflow=block lost or reordered an item: {probe.seen}"


@invariant(
    "OB-20",
    "What a sink did not get is counted, not silent: for every sink, delivered plus dropped is what was submitted.",
)
def _drops_counted(s: SinkDispatcherSubject) -> None:
    d, probe, gate = _held(s, 19, capacity=3, overflow="drop_oldest")
    gate.set()
    d.close()
    (stats,) = d.stats().values()
    assert stats.dropped == 16, f"16 of 20 items were dropped, the counter says {stats.dropped}"
    assert stats.delivered == len(probe.seen) == 4, f"the sink got {len(probe.seen)}, delivered says {stats.delivered}"
    assert stats.delivered + stats.dropped == 20, f"20 items submitted, {stats} accounted for"


@invariant("OB-21", "Each sink gets what was submitted in the order it was submitted, whatever the other sinks do.")
def _order_per_sink(s: SinkDispatcherSubject) -> None:
    d = s.make()
    slow, fast = _Probe(hang_s=0.01), _Probe()
    d.add(slow)
    d.add(fast)
    d.start()
    order = [5, 3, 9, 1, 7, 2, 8]
    for i in order:
        d.submit(i)
    d.close()
    assert slow.seen == order, f"submitted {order}; the slow sink saw {slow.seen}"
    assert fast.seen == order, f"submitted {order}; the fast sink saw {fast.seen}"


@invariant(
    "OB-22",
    "close() returns only when every sink has everything submitted and can be repeated; remove() first gives the sink "
    "what it is owed.",
)
def _close_flushes(s: SinkDispatcherSubject) -> None:
    d = s.make()
    a, b = _Probe(hang_s=0.02), _Probe()
    d.add(a)
    d.add(b)
    d.start()
    for i in range(10):
        d.submit(i)
    d.close()
    assert a.seen == b.seen == list(range(10)), f"after close the sinks had {a.seen} and {b.seen}"
    d.close()
    d.submit(10)
    d.close()
    assert a.seen[-1] == 10, "what was submitted after a close was not delivered"
    d.submit(11)
    d.remove(a)
    assert a.seen[-1] == 11, "remove() did not give the sink what it was owed"
    d.close()


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class SinkDispatcherConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> SinkDispatcherSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return SinkDispatcherSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__)
