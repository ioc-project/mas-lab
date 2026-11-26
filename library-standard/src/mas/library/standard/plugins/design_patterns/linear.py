#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Linear sequential deterministic design pattern."""

from __future__ import annotations

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

from .base import _DeterministicBase, _TurnState, check_template
from .utils import dispatch_single

DEFAULT_HANDOFF = "{task}\n\nThe previous agent ({previous}) answered:\n{answer}"


class DeterministicLinearPlugin(_DeterministicBase):
    """Linear pipeline — delegates in peer order; each agent gets the task and the previous agent's answer.

    ``params.handoff`` is the message to every agent after the first (placeholders ``{task}``, ``{previous}``,
    ``{answer}``). A peer that fails or is refused ends the chain: the turn answers with what it has, labelled.
    """

    plugin_id = "deterministic_linear@v1"
    mode = "linear"
    PARAMS = {"handoff": DEFAULT_HANDOFF}
    raw_params = frozenset({"handoff"})

    def _check_params(self, params: dict, participants: list[str]) -> None:
        check_template("handoff", str(params["handoff"]), frozenset({"task", "previous", "answer"}))

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        replies = self._replies(run, st.ledger_mark)
        if st.next_idx > 0:
            previous = replies.get(st.participants[st.next_idx - 1])
            if previous is None:
                return self._finish(q, "Deterministic linear run complete.")
            if not previous.answered or st.next_idx == len(st.participants):
                done = [replies[p] for p in st.participants[: st.next_idx] if p in replies]
                return self._finish(q, previous.text if previous.answered else self._labelled(done))
            task = str(st.params["handoff"]).format(
                task=st.original_task, previous=previous.agent, answer=previous.text
            )
        else:
            task = st.original_task
        target = st.participants[st.next_idx]
        st.next_idx += 1
        return dispatch_single(self, q, run, config, task, target)
