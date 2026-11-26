#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Staged debate deterministic design pattern."""

from __future__ import annotations

import re

from mas.library.standard.plugins.design_patterns.base import (
    DelegateReply,
    _DeterministicBase,
    _TurnState,
    check_template,
)
from mas.library.standard.plugins.design_patterns.utils import dispatch_parallel, majority_vote
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

DEFAULT_ROUNDS = 2
DEFAULT_DEBATE_PROMPT = (
    "[Staged debate — round {round}] Revise your answer using the other agents' answers below.\n\n"
    "Original task:\n{task}\n\n"
    "Other agents' answers:\n{peers}"
)


class DeterministicStagedDebatePlugin(_DeterministicBase):
    """Staged debate — round 1: every agent answers the task; each later round: every agent revises its answer
    from the other agents' answers of the round before; then a majority vote on the last round's answers.

    Params: ``rounds`` (default 2), ``debate_prompt`` (placeholders ``{round}``, ``{task}``, ``{peers}``: the
    other agents' answers of the previous round, labelled by agent, and ``{own}``: the agent's own previous
    answer, empty in round 2 for an agent that gave none), ``answer`` (a regular expression with one group, for
    instance ``FINAL ANSWER:\\s*(.+)``: the text of its last match is the answer that is shown and voted on;
    default: the whole reply). Only answers are shown and vote; a failed or refused call is left out.
    """

    plugin_id = "deterministic_staged_debate@v1"
    mode = "staged_debate"
    PARAMS = {"rounds": DEFAULT_ROUNDS, "debate_prompt": DEFAULT_DEBATE_PROMPT, "answer": ""}
    raw_params = frozenset({"debate_prompt", "answer"})

    def _check_params(self, params: dict, participants: list[str]) -> None:
        rounds = params["rounds"]
        if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
            raise ValueError(f"params.rounds must be a whole number of at least 1, not {rounds!r}")
        check_template("debate_prompt", str(params["debate_prompt"]), frozenset({"round", "task", "peers", "own"}))
        if params["answer"]:
            try:
                groups = re.compile(str(params["answer"])).groups
            except re.error as exc:
                raise ValueError(f"params.answer is not a regular expression: {exc}") from exc
            if groups != 1:
                raise ValueError(f"params.answer must have exactly one group, not {groups}")

    @staticmethod
    def _shown(reply: DelegateReply, pattern: str) -> DelegateReply:
        """The reply as it is shown and voted on: the text of the last match of ``pattern``, else the whole text."""
        found = re.findall(pattern, reply.text) if pattern else []
        return DelegateReply(reply.agent, str(found[-1]).strip() if found else reply.text, reply.outcome)

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        if st.next_idx == 0:
            st.next_idx = 1
            st.round_mark = run.max_seq()
            return dispatch_parallel(self, q, run, config, {p: st.original_task for p in st.participants})
        replies = self._replies(run, st.round_mark)
        pattern = str(st.params["answer"])
        ordered = [self._shown(replies[p], pattern) for p in st.participants if p in replies]
        if st.round_num >= int(st.params["rounds"]):
            winner = majority_vote([r.text for r in ordered if r.answered])
            if winner is not None:
                return self._finish(q, winner)
            return self._finish(q, self._labelled(ordered) or "Deterministic run complete (no outputs).")
        st.round_num += 1
        tasks = {}
        for agent in st.participants:
            peers = self._labelled([r for r in ordered if r.answered and r.agent != agent]) or "(none)"
            own = next((r.text for r in ordered if r.answered and r.agent == agent), "")
            tasks[agent] = str(st.params["debate_prompt"]).format(
                round=st.round_num, task=st.original_task, peers=peers, own=own
            )
        st.round_mark = run.max_seq()
        return dispatch_parallel(self, q, run, config, tasks)
