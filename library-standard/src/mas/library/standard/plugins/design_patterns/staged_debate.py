#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Staged debate (Du et al. 2023 multi-agent debate) deterministic design pattern."""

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
# gsm/gen_gsm.py construct_message(), with "question" for "math problem" and without the boxed-number sentence
# (that is task specific: ``params.answer_format``).
DEFAULT_DEBATE_PROMPT = (
    "These are the solutions to the question from other agents: {peers}\n\n"
    " Using the solutions from other agents as additional information, can you provide your answer to the question? \n"
    " The original question is {task}."
)
DEFAULT_PEER_BLOCK = "\n\n One agent solution: ```{reply}```"


class DeterministicStagedDebatePlugin(_DeterministicBase):
    """Multi-agent debate of Du et al. 2023.

    Reference: Du, Li, Torralba, Tenenbaum, Mordatch, "Improving Factuality and Reasoning in Language Models
    through Multi-Agent Debate", arXiv:2305.14325; code ``gsm/gen_gsm.py`` of
    https://github.com/composable-models/llm_multiagent_debate.

    Round 1: every peer of the entry agent gets ``params.first_prompt`` (the task) in parallel. Each later round:
    every peer gets one new message built from the **full** replies the *other* peers gave in the previous round
    (simultaneous talk: a reply of this round is never shown in this round), anonymous, in participant order.
    After the last round: majority vote. ``params.answer``, if set, extracts the voted text only; the shown
    replies stay whole. ``params.answer_format`` (empty by default) is a task specific sentence appended to
    every prompt. The number of debaters is ``spec.communication.peers``; ``rounds`` defaults to 2.

    The prompt params also let it express other debate prompts (``peer_block`` with ``{agent}``, ``{reply}``,
    ``{prev}``; ``peer_join``; ``no_peers``; ``{round}``, ``{rounds}`` in the prompts).

    Deviations from ``gen_gsm.py``:

    - each round is a delegate call; the peer keeps its conversation in its session working memory (the default
      of a delegate), so ``{own}`` is not in the default prompt but stays available for peers that do not;
    - the reference's round-0 task wording is the task as sent, not its "Can you solve ..." text;
    - ties of the vote go to the answer seen first (the reference leaves them to its counter order);
    - answers are compared case-folded and whitespace-collapsed; a peer that failed is left out.
    """

    plugin_id = "deterministic_staged_debate@v1"
    mode = "staged_debate"
    PARAMS = {
        "rounds": DEFAULT_ROUNDS,
        "first_prompt": "{task}",
        "debate_prompt": DEFAULT_DEBATE_PROMPT,
        "peer_block": DEFAULT_PEER_BLOCK,
        "peer_join": "",
        "no_peers": "",
        "answer": "",
        "answer_format": "",
    }
    raw_params = frozenset(
        {"first_prompt", "debate_prompt", "peer_block", "peer_join", "no_peers", "answer", "answer_format"}
    )

    def _check_params(self, params: dict, participants: list[str]) -> None:
        rounds = params["rounds"]
        if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 1:
            raise ValueError(f"params.rounds must be a whole number of at least 1, not {rounds!r}")
        check_template("first_prompt", str(params["first_prompt"]), frozenset({"task", "rounds"}))
        check_template(
            "debate_prompt", str(params["debate_prompt"]), frozenset({"round", "rounds", "task", "peers", "own"})
        )
        check_template("peer_block", str(params["peer_block"]), frozenset({"agent", "reply", "prev"}))
        if params["answer"]:
            try:
                groups = re.compile(str(params["answer"])).groups
            except re.error as exc:
                raise ValueError(f"params.answer is not a regular expression: {exc}") from exc
            if groups != 1:
                raise ValueError(f"params.answer must have exactly one group, not {groups}")

    @staticmethod
    def _extracted(reply: DelegateReply, pattern: str) -> str:
        found = re.findall(pattern, reply.text) if pattern else []
        return str(found[-1]).strip() if found else reply.text

    @staticmethod
    def _with_format(prompt: str, params: dict) -> str:
        fmt = str(params["answer_format"])
        return f"{prompt} {fmt}" if fmt else prompt

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        params = st.params
        rounds = int(params["rounds"])
        if st.next_idx == 0:
            st.next_idx = 1
            st.round_mark = run.max_seq()
            first = self._with_format(str(params["first_prompt"]).format(task=st.original_task, rounds=rounds), params)
            return dispatch_parallel(self, q, run, config, {p: first for p in st.participants})
        replies = self._replies(run, st.round_mark)
        ordered = [replies[p] for p in st.participants if p in replies]
        if st.round_num >= rounds:
            pattern = str(params["answer"])
            voted = [self._extracted(r, pattern) for r in ordered if r.answered]
            winner = majority_vote([v for v in voted if v])
            if winner is not None:
                return self._finish(q, winner)
            return self._finish(q, self._labelled(ordered) or "Deterministic run complete (no outputs).")
        st.round_num += 1
        tasks = {}
        for agent in st.participants:
            blocks = [
                str(params["peer_block"]).format(agent=r.agent, reply=r.text, prev=st.round_num - 1)
                for r in ordered
                if r.answered and r.agent != agent
            ]
            peers = str(params["peer_join"]).join(blocks) if blocks else str(params["no_peers"])
            own = next((r.text for r in ordered if r.answered and r.agent == agent), "")
            tasks[agent] = self._with_format(
                str(params["debate_prompt"]).format(
                    round=st.round_num, rounds=rounds, task=st.original_task, peers=peers, own=own
                ),
                params,
            )
        st.round_mark = run.max_seq()
        return dispatch_parallel(self, q, run, config, tasks)
