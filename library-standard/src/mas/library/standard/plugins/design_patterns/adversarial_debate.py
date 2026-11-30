#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Adversarial debate (Liang et al. 2023, MAD) deterministic design pattern, with two or more debaters."""

from __future__ import annotations

import json

from mas.library.standard.plugins.design_patterns.base import _DeterministicBase, _TurnState, check_template
from mas.library.standard.plugins.design_patterns.utils import dispatch_single
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol

# Prompts: Multi-Agents-Debate code/utils/config4tran.json, with the translation task made task-neutral.
DEFAULT_ROUNDS = 3  # Debate(max_round=3)
MAX_ROUNDS = 10  # the reference names rounds "first" to "tenth" and fails past that
_ROUND_NAMES = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")
DEFAULT_BASE = "{task}"
DEFAULT_PLAYER_META = (
    "You are a debater. Hello and welcome to the competition, which will be conducted in a debate format. "
    "It's not necessary to fully agree with each other's perspectives, as our objective is to find the correct "
    "answer.\nThe debate topic is stated as follows:\n{task}"
)
DEFAULT_MODERATOR_META = (
    "You are a moderator. There will be {debaters} debaters involved in a debate competition. They will present their "
    "answers and discuss their perspectives on the correct answer to the given question: {task}. At the end of "
    "each round, you will evaluate the answer candidates based on the following criteria:\n"
    "1. Accuracy: The degree to which the answer is correct and captures what the question asks.\n"
    "2. Clarity: The readability and naturalness of the answer."
)
DEFAULT_AFFIRMATIVE = "You think the correct answer is: {base_answer} Restate the answer and provide your reasons."
DEFAULT_NEGATIVE = "{aff_answer}\n\nYou disagree with my answer. Provide your answer and reasons."
DEFAULT_DEBATE = "{oppo_answer}\n\nDo you agree with my perspective? Please provide your reasons and answer."
DEFAULT_MODERATOR = (
    "Now the {round} round of debate for both sides has ended.\n\n"
    "Affirmative side arguing:\n{aff_answer}\n\nNegative side arguing: {neg_answer}\n\n"
    "You, as the moderator, will evaluate both sides' answers and determine if there is a clear preference for an "
    "answer candidate. If so, please summarize your reasons for supporting affirmative/negative side and give the "
    "final answer that you think is correct, and the debate will conclude. If not, the debate will continue to "
    "the next round. Now please output your answer in json format, with the format as follows: "
    '{{"Whether there is a preference": "Yes or No", "Supported Side": "Affirmative or Negative", '
    '"Reason": "", "answer": ""}}. Please strictly output in JSON format, do not output irrelevant content.'
)
DEFAULT_LAST1 = (
    "Affirmative side arguing: {aff_answer}\n\nNegative side arguing: {neg_answer}\n\n"
    "Now, what answer candidates do we have? Present them without reasons."
)
DEFAULT_LAST2 = (
    "Therefore, what is the correct answer to the question: {task}. Please summarize your reasons and give the "
    "final answer that you think is correct. Now please output your answer in json format, with the format as "
    'follows: {{"Reason": "", "answer": ""}}. Please strictly output in JSON format, do not output irrelevant '
    "content."
)
_PROMPTS = {
    "base_prompt": frozenset({"task"}),
    "player_meta_prompt": frozenset({"task"}),
    "moderator_meta_prompt": frozenset({"task", "debaters"}),
    "affirmative_prompt": frozenset({"task", "base_answer"}),
    "negative_prompt": frozenset({"task", "aff_answer"}),
    "debate_prompt": frozenset({"task", "oppo_answer"}),
    "moderator_prompt": frozenset({"task", "round", "aff_answer", "neg_answer"}),
    "judge_prompt_last1": frozenset({"task", "aff_answer", "neg_answer"}),
    "judge_prompt_last2": frozenset({"task"}),
}
_NUMBER_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _count_word(n: int) -> str:
    return _NUMBER_WORDS[n - 2] if 2 <= n <= 10 else str(n)


def _answer_of(text: str) -> str:
    """The ``answer`` field of a JSON reply; empty when the reply is not a JSON object or has no such text."""
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    value = data.get("answer") if isinstance(data, dict) else None
    return value.strip() if isinstance(value, str) else ""


class DeterministicAdversarialDebatePlugin(_DeterministicBase):
    """Multi-Agent Debate of Liang et al. 2023 (not Du et al.: that is ``deterministic_staged_debate``).

    Liang et al., "Encouraging Divergent Thinking in Large Language Models through Multi-Agent Debate",
    arXiv:2305.19118, code https://github.com/Skytliang/Multi-Agents-Debate (``code/debate4tran.py``).
    The debaters and the moderator are taken from the entry's peers: ``params.debaters`` lists the debaters
    (two or more; the first is the affirmative side, the others take the negative side) and ``params.judge``
    names the moderator. Without them, the judge is the last peer and the debaters are the others.

    Flow as in the reference: the affirmative is asked the task (its reply is the base answer); then each round
    the debaters speak one after the other (the affirmative states, round 1: its base answer, restated; each
    later debater answers the one before it; from round 2 on the affirmative answers the last debater), and
    the moderator is asked for a JSON verdict. A non-empty ``answer``
    ends the debate (as in the reference, which tests that field, not the preference flag). After ``rounds``
    (default 3) without one, the judge is asked for the candidates (``judge_prompt_last1``, which as in the
    reference shows each side's first-round answer) and then for the final JSON (``judge_prompt_last2``).
    A moderator reply that is not valid JSON counts as no preference (the reference crashes); a final reply
    that is not valid JSON or has no answer is returned as written.

    Deviations (all prompts are params):
    - The reference has two debaters. With more, every debater but the first takes the negative side and
      answers the debater before it (a ring); ``{neg_answer}`` in the moderator prompts is the replies of all
      the negative debaters, one after the other. With two debaters the flow is the reference's.
    - Prompts are task-neutral; the JSON field is ``answer``, not ``debate_translation``.
    - A delegate keeps its own chat history across calls (``spec.working_memory.persistent``, default true), as
      each reference player does; its system prompt is its manifest, so the meta prompt is prefixed to the
      first debate message of each debater and the moderator.
    - The base answer comes from the affirmative peer, not a separate baseline agent, so its history starts
      with the task; the final judge is the moderator peer and keeps its history (the reference makes a new one).
    - A peer whose call fails or is refused ends the turn with that failure; the reference raises.
    - At most 10 rounds (the reference names rounds only up to the tenth).
    """

    plugin_id = "deterministic_adversarial_debate@v1"
    mode = "adversarial_debate"
    PARAMS = {
        "rounds": DEFAULT_ROUNDS,
        "debaters": [],
        "judge": "",
        "base_prompt": DEFAULT_BASE,
        "player_meta_prompt": DEFAULT_PLAYER_META,
        "moderator_meta_prompt": DEFAULT_MODERATOR_META,
        "affirmative_prompt": DEFAULT_AFFIRMATIVE,
        "negative_prompt": DEFAULT_NEGATIVE,
        "debate_prompt": DEFAULT_DEBATE,
        "moderator_prompt": DEFAULT_MODERATOR,
        "judge_prompt_last1": DEFAULT_LAST1,
        "judge_prompt_last2": DEFAULT_LAST2,
    }
    raw_params = frozenset(_PROMPTS)

    def _check_params(self, params: dict, participants: list[str]) -> None:
        rounds = params["rounds"]
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= MAX_ROUNDS:
            raise ValueError(f"params.rounds must be a whole number from 1 to {MAX_ROUNDS}, not {rounds!r}")
        judge = str(params["judge"] or "").strip()
        debaters = params["debaters"]
        if not isinstance(debaters, (list, tuple)) or not all(isinstance(d, str) and d.strip() for d in debaters):
            raise ValueError(f"params.debaters must be a list of agent names, not {debaters!r}")
        debaters = [d.strip() for d in debaters]
        if debaters and not judge:
            rest = [p for p in participants if p not in debaters]
            if len(rest) != 1:
                raise ValueError(f"params.judge must name the moderator: peers not in params.debaters are {rest}")
            judge = rest[0]
        elif judge and not debaters:
            debaters = [p for p in participants if p != judge]
        elif not judge:
            judge, debaters = participants[-1], list(participants[:-1])
        if len(debaters) < 2:
            raise ValueError(
                f"deterministic_adversarial_debate needs at least 2 debaters and a judge among its peers, "
                f"got debaters {debaters} and judge {judge!r}; name them with params.debaters and params.judge"
            )
        for role, agent in (*(("debaters", d) for d in debaters), ("judge", judge)):
            self._role({role: agent}, role, participants)
        if len({*debaters, judge}) != len(debaters) + 1:
            raise ValueError(f"params.debaters and params.judge must be different agents: {debaters}, {judge!r}")
        params["debaters"], params["judge"] = debaters, judge
        for name, allowed in _PROMPTS.items():
            check_template(name, str(params[name]), allowed)

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        p = st.params
        replies = self._transcript(run, st.ledger_mark)
        failed = next((r for r in replies if not r.answered), None)
        if failed is not None:
            return self._finish(q, self._labelled([failed]))
        text = [r.text for r in replies]
        debaters, judge = p["debaters"], p["judge"]
        d = len(debaters)
        m = d + 1  # calls per round: the debaters, then the moderator
        n, rounds, task = len(text), int(p["rounds"]), st.original_task
        if n > m and (n - 1) % m == 0 and n - 1 <= m * rounds:  # a moderator reply has just come in
            answer = _answer_of(text[-1])
            if answer:
                return self._finish(q, answer)
        if n == m * rounds + 3:  # the final judge reply
            return self._finish(q, _answer_of(text[-1]) or text[-1])
        if n == 0:
            return self._ask(st, q, run, config, debaters[0], str(p["base_prompt"]).format(task=task))
        if n == m * rounds + 1:
            last1 = str(p["judge_prompt_last1"]).format(
                task=task, aff_answer=text[1], neg_answer="\n\n".join(text[2 : 1 + d])
            )
            return self._ask(st, q, run, config, judge, last1)
        if n == m * rounds + 2:
            return self._ask(st, q, run, config, judge, str(p["judge_prompt_last2"]).format(task=task))
        k, j = divmod(n - 1, m)  # k rounds are over; this call is the j-th of round k + 1
        first = k == 0
        if j == 0:
            prompt = (
                str(p["affirmative_prompt"]).format(task=task, base_answer=text[0])
                if first
                else str(p["debate_prompt"]).format(task=task, oppo_answer=text[n - 2])
            )
            return self._ask(st, q, run, config, debaters[0], self._with_meta(p, "player", task, first, prompt))
        if j < d:
            prompt = (
                str(p["negative_prompt"]).format(task=task, aff_answer=text[n - 1])
                if first
                else str(p["debate_prompt"]).format(task=task, oppo_answer=text[n - 1])
            )
            return self._ask(st, q, run, config, debaters[j], self._with_meta(p, "player", task, first, prompt))
        prompt = str(p["moderator_prompt"]).format(
            task=task, round=_ROUND_NAMES[k], aff_answer=text[n - d], neg_answer="\n\n".join(text[n - d + 1 : n])
        )
        return self._ask(st, q, run, config, judge, self._with_meta(p, "moderator", task, first, prompt, d))

    @staticmethod
    def _with_meta(params: dict, who: str, task: str, first: bool, prompt: str, debaters: int = 2) -> str:
        """The first debate message of a role carries its meta prompt (a delegate's system prompt is its manifest)."""
        if not first:
            return prompt
        meta = str(params[f"{who}_meta_prompt"])
        meta = meta.format(task=task, debaters=_count_word(debaters)) if who == "moderator" else meta.format(task=task)
        return f"{meta}\n\n{prompt}"

    def _ask(
        self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig, agent: str, prompt: str
    ) -> list[EgressSymbol]:
        st.next_idx += 1
        return dispatch_single(self, q, run, config, prompt, agent)
