#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from mas.lab.benchmark.pipeline.channel import (
    InprocChannel,
    get_channel,
    make_channel,
    reset_channel,
    set_channel,
)
from mas.lab.benchmark.pipeline.counters import counters, reset_counters
from mas.lab.benchmark.pipeline.digest import rolling_digest
from mas.lab.benchmark.pipeline.keys import RunKey
from mas.lab.benchmark.pipeline.lifecycle import attempt_reset, begin_run, terminal_run


@pytest.mark.asyncio
async def test_v2_envelope_offsets_digest() -> None:
    ch = make_channel()
    sid = "exp/sc/item1/r1#1"
    bodies = [{"kind": "llm_call_end", "n": i} for i in range(5)]
    digest = ""
    for body in bodies:
        digest = rolling_digest(digest, body)
        ch.publish_sync(sid, body)
    frames = ch.replay(sid)
    assert [f.offset for f in frames] == [0, 1, 2, 3, 4]
    assert frames[-1].digest == digest
    sealed = await ch.seal(sid)
    assert sealed == digest
    assert ch.final_digest(sid) == digest


@pytest.mark.asyncio
async def test_v2_subscribe_from_offset() -> None:
    ch = InprocChannel()
    ch.bind_loop(asyncio.get_running_loop())
    sid = "s"
    for i in range(4):
        ch.publish_sync(sid, {"kind": "x", "i": i})
    seen = []

    async def consume() -> None:
        async for frame in ch.subscribe(sid, from_offset=2):
            seen.append(frame.offset)
            if frame.offset >= 3:
                break

    await asyncio.wait_for(consume(), timeout=2)
    assert seen == [2, 3]


@pytest.mark.asyncio
async def test_v2_channel_backpressure() -> None:
    ch = InprocChannel()
    ch.bind_loop(asyncio.get_running_loop())
    sid = "s"
    for i in range(5):
        ch.publish_sync(sid, {"kind": "x", "i": i})
    dropped = []

    async def consume_drop() -> None:
        async for frame in ch.subscribe(sid, from_offset=0, overflow="drop-newest", bound=2):
            dropped.append(frame.offset)
            if len(dropped) >= 2:
                break

    await asyncio.wait_for(consume_drop(), timeout=2)
    assert dropped == [0, 1]


@pytest.mark.asyncio
async def test_v2_channel_backpressure_block_never_drops() -> None:
    ch = InprocChannel()
    ch.bind_loop(asyncio.get_running_loop())
    sid = "s"
    for i in range(5):
        ch.publish_sync(sid, {"kind": "x", "i": i})
    seen: list[int] = []

    async def consume_block() -> None:
        async for frame in ch.subscribe(sid, from_offset=0, overflow="block", bound=2):
            seen.append(frame.offset)
            if frame.offset >= 4:
                break

    await asyncio.wait_for(consume_block(), timeout=2)
    assert seen == [0, 1, 2, 3, 4]


@pytest.mark.asyncio
async def test_v2_lifecycle_once() -> None:
    reset_counters()
    ch = InprocChannel()
    set_channel(ch)
    key = RunKey("e", "s", "item1", "r1", attempt=1)
    begin_run(key)
    attempt_reset(key)
    terminal_run(key, "ok")
    kinds = [f.kind for f in ch.replay(key.stream_id())]
    assert kinds.count("run.started") == 1
    assert kinds.count("run.attempt_reset") == 1
    assert kinds.count("run.terminal") == 1
    assert counters().lifecycle["run.started"] == 1


def test_reset_channel_does_not_leave_the_first_channel(tmp_path: Path) -> None:
    previous = get_channel()
    try:
        first = make_channel()
        token = set_channel(first)
        second = make_channel()
        nested = set_channel(second)
        assert get_channel() is second
        reset_channel(nested)
        assert get_channel() is first
        reset_channel(token)
        assert get_channel() is not first
        assert get_channel() is not second
        seen: list[object] = []

        def worker() -> None:
            seen.append(get_channel())

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        assert seen == [get_channel()]
        assert seen[0] is not first
        assert seen[0] is not second
    finally:
        set_channel(previous)


@pytest.mark.asyncio
async def test_a_live_consumer_gets_a_runs_events_in_order() -> None:
    ch = make_channel()
    ch.bind_loop(asyncio.get_running_loop())
    sid = "e/s/item1/r1#1"
    seen: list[int] = []

    async def consume() -> None:
        async for frame in ch.subscribe(sid):
            seen.append(frame.body["n"])

    task = asyncio.create_task(consume())
    for n in range(10):  # published while the consumer waits, from a worker thread
        await asyncio.to_thread(ch.publish_sync, sid, {"kind": "x", "n": n})
    await ch.seal(sid)
    await asyncio.wait_for(task, timeout=2)
    assert seen == list(range(10))


@pytest.mark.asyncio
async def test_a_finished_run_is_replayed_from_its_events_file(tmp_path) -> None:
    from mas.library.standard.lib.observability.trace_io import TraceWriter, read_events

    events = tmp_path / "events.jsonl"
    writer = TraceWriter(events)
    for n in range(6):
        writer.write({"kind": "x", "n": n})
    writer.close()
    ch = make_channel()
    ch.bind_loop(asyncio.get_running_loop())
    sid = "cached"
    for record in read_events(events):  # what a cache hit does
        ch.publish_sync(sid, record)
    ch.seal_sync(sid)
    seen = [frame.body["n"] async for frame in ch.subscribe(sid)]
    assert seen == list(range(6))
    assert [f.offset for f in ch.replay(sid)] == list(range(6))
