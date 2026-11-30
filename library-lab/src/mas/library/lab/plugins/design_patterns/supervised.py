#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Supervised deterministic design pattern."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.base import _DeterministicBase, _TurnState, check_template
from mas.library.standard.plugins.design_patterns.utils import dispatch_parallel, dispatch_single
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

DEFAULT_REVIEW_PROMPT = (
    "You are reviewing the outputs of {count} worker agent(s) for the following task.\n\n"
    "Task: {task}\n\n"
    "Worker outputs:\n{outputs}\n\n"
    "Synthesise these outputs into a single, coherent final answer."
)


class DeterministicSupervisedPlugin(_DeterministicBase):
    """Supervised — the workers answer in parallel; the supervisor reviews their outputs and answers.

    Params: ``supervisor`` (the peer that reviews, every other peer is a worker; default: the last peer),
    ``review_prompt`` (placeholders ``{count}``, ``{task}``, ``{outputs}``: every worker's reply labelled by
    agent, a failed or refused call marked as such). When no worker answers, the supervisor is not asked and
    the turn returns the workers' replies. When the supervisor does not answer, the turn returns every reply,
    labelled.

    Differs from ``parallel``: outputs are not concatenated verbatim — a dedicated agent
    actively reviews and synthesises them.
    Differs from ``linear``: workers are independent, not a sequential chain.
    Differs from ``voting``: no election — the supervisor produces a synthesis, not a vote.
    """

    plugin_id = "deterministic_supervised@v1"
    mode = "supervised"
    PARAMS = {"supervisor": "", "review_prompt": DEFAULT_REVIEW_PROMPT}
    raw_params = frozenset({"review_prompt"})

    def _check_params(self, params: dict, participants: list[str]) -> None:
        if not params["supervisor"] and participants:
            params["supervisor"] = participants[-1]
        supervisor = self._role(params, "supervisor", participants)
        if participants == [supervisor]:
            raise ValueError(f"deterministic_supervised needs at least one worker besides {supervisor!r}")
        check_template("review_prompt", str(params["review_prompt"]), frozenset({"count", "task", "outputs"}))

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        supervisor = str(st.params["supervisor"])
        workers = [p for p in st.participants if p != supervisor]
        replies = self._replies(run, st.ledger_mark)
        done = [replies[p] for p in workers if p in replies]
        if st.next_idx == 0:
            st.next_idx = 1
            return dispatch_parallel(self, q, run, config, {w: st.original_task for w in workers})
        if st.next_idx == 1:
            if not any(r.answered for r in done):
                return self._finish(q, self._labelled(done) or "Supervised review complete.")
            st.next_idx = 2
            review = str(st.params["review_prompt"]).format(
                count=len(workers), task=st.original_task, outputs=self._labelled(done)
            )
            return dispatch_single(self, q, run, config, review, supervisor)
        verdict = replies.get(supervisor)
        if verdict is not None and verdict.answered:
            return self._finish(q, verdict.text)
        return self._finish(q, self._labelled([*done, *([verdict] if verdict else [])]))
