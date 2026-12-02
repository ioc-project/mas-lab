#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parallel fan-out deterministic design pattern."""

from __future__ import annotations

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

from .base import _DeterministicBase, _TurnState
from .utils import dispatch_parallel


class DeterministicParallelPlugin(_DeterministicBase):
    """Parallel fan-out — all agents get the same task; the replies are concatenated, labelled by agent."""

    plugin_id = "deterministic_parallel@v1"
    mode = "parallel"

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        if st.next_idx == 0:
            st.next_idx = 1
            return dispatch_parallel(self, q, run, config, {p: st.original_task for p in st.participants})
        replies = self._replies(run, st.ledger_mark)
        merged = self._labelled([replies[p] for p in st.participants if p in replies])
        return self._finish(q, merged or "Deterministic parallel run complete.")
