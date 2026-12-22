#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The streaming JSONL readers open plain and compressed trace files alike."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.standard.lib.jsonl_iter import iter_jsonl_records
from mas.library.standard.lib.observability.trace_io import TraceWriter

RECORDS = [{"kind": "a", "n": 1}, {"kind": "b", "n": 2}, {"kind": "c", "n": 3}]


def _write(path: Path, compression: str) -> Path:
    writer = TraceWriter(path, compression=compression)
    for record in RECORDS:
        writer.write(record)
    writer.close()
    return path


def test_iter_skips_blank_lines_and_non_objects(tmp_path: Path) -> None:
    path = tmp_path / "mixed.jsonl"
    path.write_text(json.dumps(RECORDS[0]) + "\n\n[1]\n" + json.dumps(RECORDS[1]) + "\n")
    assert [r for batch in iter_jsonl_records(path) for r in batch] == RECORDS[:2]
