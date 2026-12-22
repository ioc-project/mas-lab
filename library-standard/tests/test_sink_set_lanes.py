#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SinkSet: one queue and one worker per sink, overflow policies, isolation of a failing or slow sink."""

from __future__ import annotations

import threading

import pytest
from mas.library.standard.plugins.observability.sink_set import SinkSet
from mas.runtime.contracts.sink_dispatcher import SinkOverflow


class Recorder:
    plugin_id = "recorder"

    def __init__(self) -> None:
        self.seen: list[object] = []

    def on_transition(self, transition: object) -> None:
        self.seen.append(transition)


class Gated:
    """A sink that holds every delivery until the test opens the gate."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.seen: list[object] = []

    def on_transition(self, transition: object) -> None:
        self.entered.set()
        self.gate.wait(10)
        self.seen.append(transition)


class Boom:
    def on_transition(self, transition: object) -> None:
        raise RuntimeError("nope")


class NoHook:
    pass


def test_invalid_parameters_are_refused():
    with pytest.raises(ValueError, match="capacity"):
        SinkSet(capacity=0)
    with pytest.raises(ValueError, match="overflow"):
        SinkSet(overflow="sideways")
    with pytest.raises(ValueError, match="timeout_s"):
        SinkSet(timeout_s=0)


def test_add_is_idempotent_and_names_are_unique():
    sinks = SinkSet()
    first, second = Recorder(), Recorder()
    sinks.add(first)
    sinks.add(first)
    sinks.add(second)
    assert len(sinks) == 2
    assert set(sinks.stats()) == {"recorder", "recorder#2"}


def test_inline_delivery_before_start_and_failures_are_counted():
    sinks = SinkSet()
    rec, boom, plain = Recorder(), Boom(), NoHook()
    for sink in (rec, boom, plain):
        sinks.add(sink)
    sinks.submit("t1")
    assert rec.seen == ["t1"]
    stats = sinks.stats()
    assert stats["recorder"].delivered == 1
    assert stats["Boom"].failed == 1
    assert stats["NoHook"].delivered == 0


def test_threaded_delivery_drain_and_close():
    sinks = SinkSet()
    rec = Recorder()
    sinks.add(rec)
    sinks.start()
    for i in range(5):
        sinks.submit(i)
    sinks.drain()
    assert rec.seen == [0, 1, 2, 3, 4]
    sinks.close()
    assert sinks.stats()["recorder"].delivered == 5
    sinks.submit(5)  # a closed lane restarts its worker
    sinks.drain()
    assert rec.seen[-1] == 5
    sinks.close()


def test_remove_delivers_what_is_owed_then_forgets_the_sink():
    sinks = SinkSet()
    rec = Recorder()
    sinks.add(rec)
    sinks.start()
    sinks.submit("a")
    sinks.remove(rec)
    assert rec.seen == ["a"]
    assert len(sinks) == 0
    sinks.remove(rec)  # unknown sink is ignored


def test_drop_oldest_counts_what_was_lost():
    sinks = SinkSet(capacity=1, overflow="drop_oldest")
    gated = Gated()
    sinks.add(gated)
    sinks.start()
    sinks.submit("first")
    assert gated.entered.wait(10)  # the worker holds "first"
    sinks.submit("second")
    sinks.submit("third")  # queue full: "second" is dropped
    gated.gate.set()
    sinks.close()
    assert gated.seen == ["first", "third"]
    assert sinks.stats()["Gated"].dropped == 1


def test_fail_overflow_raises_and_counts():
    sinks = SinkSet(capacity=1, overflow="fail")
    gated = Gated()
    sinks.add(gated)
    sinks.start()
    sinks.submit("first")
    assert gated.entered.wait(10)
    sinks.submit("second")
    with pytest.raises(SinkOverflow, match="Gated"):
        sinks.submit("third")
    gated.gate.set()
    sinks.close()
    assert gated.seen == ["first", "second"]
    assert sinks.stats()["Gated"].dropped == 1


def test_block_overflow_makes_the_producer_wait():
    sinks = SinkSet(capacity=1, overflow="block")
    gated = Gated()
    sinks.add(gated)
    sinks.start()
    sinks.submit("first")
    assert gated.entered.wait(10)
    sinks.submit("second")
    producer = threading.Thread(target=sinks.submit, args=("third",))
    producer.start()
    gated.gate.set()
    producer.join(10)
    assert not producer.is_alive()
    sinks.close()
    assert gated.seen == ["first", "second", "third"]


def test_slow_sink_is_left_behind_and_counted():
    sinks = SinkSet(timeout_s=0.01)
    gated = Gated()
    boom = Boom()
    rec = Recorder()
    for sink in (gated, boom, rec):
        sinks.add(sink)
    sinks.submit("x")
    stats = sinks.stats()
    assert stats["Gated"].timed_out == 1
    assert stats["Boom"].failed == 1
    assert stats["recorder"].delivered == 1
    gated.gate.set()


def test_timeout_that_is_met_delivers():
    sinks = SinkSet(timeout_s=5.0)
    rec = Recorder()
    sinks.add(rec)
    sinks.start()
    sinks.submit("ok")
    sinks.close()
    assert rec.seen == ["ok"]
    assert sinks.stats()["recorder"].delivered == 1
