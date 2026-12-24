#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The in-memory channel releases old sealed streams."""

from __future__ import annotations

from mas.lab.benchmark.pipeline.channel import InprocChannel


def test_inproc_channel_releases_old_sealed_streams_and_keeps_their_digest():
    channel = InprocChannel()
    channel.MAX_SEALED_STREAMS = 2
    digests = {}
    for i in range(4):
        channel.publish_sync(f"run/{i}", {"kind": "e", "i": i})
        digests[i] = channel.seal_sync(f"run/{i}")
    assert set(channel._streams) == {"run/2", "run/3"}
    assert channel.is_sealed("run/0") and channel.final_digest("run/0") == digests[0]
    assert channel.replay("run/0") == []


def test_a_stream_with_a_waiter_is_kept_and_a_reopened_one_is_skipped():
    channel = InprocChannel()
    channel.MAX_SEALED_STREAMS = 1
    channel.publish_sync("run/0", {"kind": "e"})
    channel.seal_sync("run/0")
    channel._streams["run/0"].waiters.append(object())  # a reader is still waiting on it
    channel.publish_sync("run/1", {"kind": "e"})
    channel.seal_sync("run/1")  # run/0 is the oldest, but it has a waiter: kept
    assert "run/0" in channel._streams
    channel._streams["run/0"].waiters.clear()
    channel._streams["run/0"].sealed = False  # reopened for a rerun
    channel._release_old_streams()
    assert "run/0" in channel._streams


def test_should_pump_falls_back_to_replay_when_the_channel_has_no_frame_reader():
    from types import SimpleNamespace

    from mas.lab.benchmark.pipeline.scheduler import _should_pump

    node = SimpleNamespace(depends_on=[], key=None)
    quiet = SimpleNamespace(is_sealed=lambda s: False, replay=lambda s: [])
    busy = SimpleNamespace(is_sealed=lambda s: False, replay=lambda s: [1])
    assert not _should_pump(quiet, node, "s", live=False)
    assert _should_pump(busy, node, "s", live=False)
    with_frame = SimpleNamespace(is_sealed=lambda s: False, frame=lambda s, i: object())
    assert _should_pump(with_frame, node, "s", live=False)
    sealed = SimpleNamespace(is_sealed=lambda s: True)
    assert _should_pump(sealed, node, "s", live=False)
