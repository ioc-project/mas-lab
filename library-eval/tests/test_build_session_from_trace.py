#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``build_session_from_trace`` reads the trace through the shared reader."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("metrics_computation_engine")

from mas.library.eval.mce.registry_api import build_session_from_trace  # noqa: E402
from mas.library.standard.lib.observability.trace_io import TraceWriter  # noqa: E402


def test_missing_trace_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_session_from_trace(tmp_path / "events.jsonl")


@pytest.mark.parametrize("compression", ["none", "zstd"])
def test_a_trace_without_valid_records_is_refused(tmp_path: Path, compression: str) -> None:
    path = tmp_path / "events.jsonl"
    TraceWriter(path, compression=compression).close()
    path.touch()
    with pytest.raises(ValueError, match="No valid traces"):
        build_session_from_trace(path)
