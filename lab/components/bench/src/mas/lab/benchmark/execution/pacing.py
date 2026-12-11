#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the ``llm_scheduler`` layer made the model calls of a batch wait, for the batch's summary lines."""

from __future__ import annotations

from typing import Any


def pacing_totals(before: Any = None) -> Any:
    """Without ``before``: the totals now (take it before a batch). With it: the summary of the batch, empty when
    no call was paced or the scheduler plugin is not installed."""
    try:
        from mas.library.standard.lib.llm_scheduler import wait_summary, wait_totals
    except ImportError:
        return "" if before is not None else None
    now = wait_totals()
    return now if before is None else wait_summary(before, now)
