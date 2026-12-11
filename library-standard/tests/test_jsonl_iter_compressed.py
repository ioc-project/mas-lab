#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The streaming JSONL readers open plain and compressed trace files alike."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.standard.lib.jsonl_iter import iter_jsonl_records, peek_jsonl
from mas.runtime.trace_io import TraceWriter

RECORDS = [{"kind": "a", "n": 1}, {"kind": "b", "n": 2}, {"kind": "c", "n": 3}]


def _write(path: Path, compression: str) -> Path:
    writer = TraceWriter(path, compression=compression)
    for record in RECORDS:
        writer.write(record)
    writer.close()
    return path


@pytest.mark.parametrize("compression", ["none", "zstd"])
def test_peek_and_iter_read_both_formats(tmp_path: Path, compression: str) -> None:
    path = _write(tmp_path / "events.jsonl", compression)
    assert peek_jsonl(path) == RECORDS[0]
    batches = list(iter_jsonl_records(path, batch_size=2))
    assert [len(batch) for batch in batches] == [2, 1]
    assert [r for batch in batches for r in batch] == RECORDS


def test_peek_skips_blank_lines_and_rejects_non_objects(tmp_path: Path) -> None:
    blank_first = tmp_path / "blank.jsonl"
    blank_first.write_text("\n  \n" + json.dumps(RECORDS[0]) + "\n")
    assert peek_jsonl(blank_first) == RECORDS[0]

    not_object = tmp_path / "list.jsonl"
    not_object.write_text("[1, 2]\n")
    assert peek_jsonl(not_object) is None

    assert peek_jsonl(tmp_path / "missing.jsonl") is None
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n")
    assert peek_jsonl(empty) is None


def test_iter_skips_blank_lines_and_non_objects(tmp_path: Path) -> None:
    path = tmp_path / "mixed.jsonl"
    path.write_text(json.dumps(RECORDS[0]) + "\n\n[1]\n" + json.dumps(RECORDS[1]) + "\n")
    assert [r for batch in iter_jsonl_records(path) for r in batch] == RECORDS[:2]
