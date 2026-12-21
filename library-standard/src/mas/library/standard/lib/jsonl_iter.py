#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Streaming JSONL readers — line-at-a-time, never ``read_text`` the whole file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from mas.library.standard.lib.observability.trace_io import open_trace


def iter_jsonl_records(
    path: Path | str,
    *,
    batch_size: int = 256,
) -> Iterator[list[dict[str, Any]]]:
    """Yield batches of JSON objects from a JSONL file.

    Opens the file once and parses line by line. Suitable for large traces
    that must not be loaded as a single string.
    """
    dest = Path(path)
    size = max(1, int(batch_size))
    batch: list[dict[str, Any]] = []
    with open_trace(dest) as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                batch.append(parsed)
            if len(batch) >= size:
                yield batch
                batch = []
    if batch:
        yield batch
