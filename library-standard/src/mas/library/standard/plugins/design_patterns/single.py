#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Single-agent deterministic design pattern."""

from __future__ import annotations

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

from .base import _DeterministicBase, _TurnState
from .utils import dispatch_single


class DeterministicSingleAgentPlugin(_DeterministicBase):
    """Single-agent delegation — routes to the first peer, no LLM loop."""

    plugin_id = "deterministic_single@v1"
    mode = "single"

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        agent = st.participants[0]
        if st.next_idx == 0:
            st.next_idx = 1
            return dispatch_single(self, q, run, config, st.original_task, agent)
        reply = self._replies(run, st.ledger_mark).get(agent)
        if reply is None:
            return self._finish(q, "Deterministic single run complete.")
        return self._finish(q, reply.text if reply.answered else self._label(reply))
