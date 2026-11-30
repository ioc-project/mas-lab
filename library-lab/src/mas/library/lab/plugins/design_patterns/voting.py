#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Voting (majority-vote) deterministic design pattern."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.base import _DeterministicBase, _TurnState
from mas.library.standard.plugins.design_patterns.utils import dispatch_parallel, majority_vote
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol


class DeterministicVotingPlugin(_DeterministicBase):
    """Parallel fan-out with a majority vote on the answers (see ``majority_vote``).

    Only answers vote: a failed or refused call does not. With no answer at all, the turn returns the replies,
    labelled by agent.
    """

    plugin_id = "deterministic_voting@v1"
    mode = "voting"

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        if st.next_idx == 0:
            st.next_idx = 1
            return dispatch_parallel(self, q, run, config, {p: st.original_task for p in st.participants})
        replies = self._replies(run, st.ledger_mark)
        ordered = [replies[p] for p in st.participants if p in replies]
        winner = majority_vote([r.text for r in ordered if r.answered])
        if winner is not None:
            return self._finish(q, winner)
        return self._finish(q, self._labelled(ordered) or "Deterministic run complete (no outputs).")
