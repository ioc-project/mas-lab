#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``EvalContract.replay_jsonl`` feeds the events of a plain or compressed trace file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mas.lab.evaluation.eval_contract import EvalContract
from mas.library.standard.lib.observability.trace_io import TraceWriter


class _Recorder(EvalContract):
    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []

    def on_event(self, event: dict[str, Any]) -> None:
        self.seen.append(event)


RECORDS = [{"kind": "a", "n": 1}, {"kind": "b", "text": "x" * 600}, {"kind": "c", "n": 3}]


@pytest.mark.parametrize("compression", ["none", "zstd"])
def test_replay_reads_plain_and_compressed_files(tmp_path: Path, compression: str) -> None:
    path = tmp_path / "events.jsonl"
    writer = TraceWriter(path, compression=compression)
    for record in RECORDS:
        writer.write(record)
    writer.close()
    plugin = _Recorder()
    plugin.replay_jsonl(path)
    assert plugin.seen == RECORDS


def test_replay_skips_blank_and_broken_lines(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(json.dumps(RECORDS[0]) + "\n\nnot json\n" + json.dumps(RECORDS[2]) + "\n")
    plugin = _Recorder()
    plugin.replay_jsonl(path)
    assert plugin.seen == [RECORDS[0], RECORDS[2]]
