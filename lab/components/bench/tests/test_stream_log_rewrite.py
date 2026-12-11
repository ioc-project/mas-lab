#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A rerun that replays a run from the cache must not append its stream to the old file."""

from __future__ import annotations

from mas.lab.benchmark.pipeline.channel import make_channel
from mas.runtime.trace_io import is_zstd


def test_stream_file_holds_one_copy_after_a_second_process_replays_it(tmp_path):
    for _ in range(3):  # three batches, each a fresh channel on the same cache folder
        channel = make_channel(log_root=tmp_path)
        for i in range(5):
            channel.publish_sync("exp/s/item/r1#1", {"kind": "k", "i": i})
        channel.seal_sync("exp/s/item/r1#1")
        channel.close()
    log = channel.log
    assert is_zstd(next(tmp_path.glob("*.jsonl")))
    frames = log.load_file("exp/s/item/r1#1")
    assert [f.offset for f in frames] == [0, 1, 2, 3, 4]
