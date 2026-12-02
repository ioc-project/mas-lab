#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``deterministic_staged_debate`` against the reference of Du et al. 2023 (``gsm/gen_gsm.py``), and the
parameter set that makes it the 'decentralized' architecture of agent-scaling (``multiagent_decentralized.py``)."""

from __future__ import annotations

from dp_kernel_driver import driver
from mas.library.standard.plugins.design_patterns.staged_debate import DeterministicStagedDebatePlugin
from mas.library.standard.plugins.design_patterns.voting import DeterministicVotingPlugin

PEERS = ["a", "b", "c"]
BOXED = (
    "Your final answer should be a single numerical number, in the form \\boxed{answer}, at the end of your response."
)


def _reference_message(others: list[str], question: str) -> str:
    """construct_message() of gen_gsm.py, with 'question' for 'math problem' and the boxed sentence left out."""
    out = "These are the solutions to the question from other agents: "
    for reply in others:
        out += f"\n\n One agent solution: ```{reply}```"
    return (
        out
        + "\n\n Using the solutions from other agents as additional information, can you provide your answer to the"
        + f" question? \n The original question is {question}."
    )


def _round_one(d, replies: dict[str, str]) -> dict[str, str]:
    for agent, text in replies.items():
        d.reply(agent, text)
    return {c.agent: c.task for c in d.calls[len(replies) :]}


def test_default_debate_message_is_the_reference_message_for_three_peers() -> None:
    d = driver(DeterministicStagedDebatePlugin, PEERS)
    d.start("Q?")
    assert [c.task for c in d.calls] == ["Q?"] * 3  # round 0 sends the question as is
    second = _round_one(d, {"a": "A1", "b": "B1", "c": "C1"})
    assert second["a"] == _reference_message(["B1", "C1"], "Q?")
    assert second["b"] == _reference_message(["A1", "C1"], "Q?")
    assert second["c"] == _reference_message(["A1", "B1"], "Q?")
    assert second["a"].startswith(
        "These are the solutions to the question from other agents: \n\n One agent solution: ```B1```"
    )
    assert "Your previous answer" not in second["a"] and "boxed" not in second["a"]


def test_an_agent_never_sees_itself() -> None:
    d = driver(DeterministicStagedDebatePlugin, PEERS)
    d.start("Q")
    second = _round_one(d, {"a": "ONLY-A", "b": "ONLY-B", "c": "ONLY-C"})
    for agent, own in (("a", "ONLY-A"), ("b", "ONLY-B"), ("c", "ONLY-C")):
        assert own not in second[agent]
        assert second[agent].count("One agent solution") == 2


def test_answer_format_is_a_final_sentence_of_every_prompt() -> None:
    d = driver(DeterministicStagedDebatePlugin, ["a", "b"], params={"answer_format": BOXED})
    d.start("Q")
    assert d.calls[0].task == f"Q {BOXED}"
    second = _round_one(d, {"a": "A1", "b": "B1"})
    assert second["a"].endswith(f"The original question is Q. {BOXED}")


def test_answers_are_extracted_only_for_the_vote() -> None:
    d = driver(DeterministicStagedDebatePlugin, PEERS, params={"answer": r"\\boxed\{(.+?)\}"})
    d.start("Q")
    second = _round_one(d, {"a": r"so \boxed{4}", "b": r"hmm \boxed{5}", "c": r"ok \boxed{4}"})
    assert r"```hmm \boxed{5}```" in second["a"] and r"```so \boxed{4}```" in second["b"]  # shown whole
    d.reply("a", r"final \boxed{7}")
    d.reply("b", r"final \boxed{9}")
    d.reply("c", r"final \boxed{7}")
    assert d.answer == "7"


def test_talk_is_simultaneous() -> None:
    # a's round-2 reply comes in while b and c still talk: it must not reach them in round 2.
    d = driver(DeterministicStagedDebatePlugin, PEERS, params={"rounds": 3})
    d.start("Q")
    _round_one(d, {"a": "A1", "b": "B1", "c": "C1"})
    assert len(d.calls) == 6 and len(d.open) == 3  # all three round-2 calls are out before any answer
    d.reply("a", "A2-NEW")
    assert len(d.calls) == 6  # nothing sent until the whole round is in
    d.reply("b", "B2")
    d.reply("c", "C2")
    third = {c.agent: c.task for c in d.calls[6:]}
    assert "A1" not in third["b"] and "B1" not in third["b"] and "A2-NEW" in third["b"]
    assert all("A2-NEW" not in c.task for c in d.calls[3:6])


def test_rounds_one_is_the_parallel_vote() -> None:
    answers = {"a": "x", "b": "X", "c": "y", "d": "Y"}
    deb = driver(DeterministicStagedDebatePlugin, list(answers), params={"rounds": 1})
    vote = driver(DeterministicVotingPlugin, list(answers))
    for d in (deb, vote):
        d.start("Q")
    assert [(c.agent, c.task) for c in deb.calls] == [(c.agent, c.task) for c in vote.calls]
    for agent, text in answers.items():
        deb.reply(agent, text)
        vote.reply(agent, text)
    assert deb.answer == vote.answer == "x"  # x and y tie at 2: the first seen


def test_default_rounds_is_two_and_the_answer_is_the_majority_of_the_last_round() -> None:
    d = driver(DeterministicStagedDebatePlugin, PEERS)
    d.start("Q")
    _round_one(d, {"a": "1", "b": "2", "c": "3"})
    assert len(d.calls) == 6
    for agent, text in {"a": "2", "b": "3", "c": "3"}.items():
        d.reply(agent, text)
    assert len(d.calls) == 6 and d.answer == "3"


# agent-scaling, agent_scaling/agents/multiagent_decentralized.py (arXiv:2305.14325 adapted to tool agents),
# paper configuration run_conf/agent/multi-agent-decentralized.yaml: n_base_agents 3, max_rounds 10.
AGENT_SCALING_DECENTRALIZED = {
    "rounds": 10,
    "first_prompt": (
        "Round 1: produce your best candidate answer to the task independently. "
        "Use the available tools and submit your final answer when ready.\n\nTask: {task}"
    ),
    "debate_prompt": (
        "Debate round {round} of {rounds}.\n\n"
        "Below are your peers' answers from the previous round. Read them carefully. "
        "Identify points where you agree, points where they erred, and points where "
        "you missed something. Then produce your updated final answer for this round. "
        "You may defend your previous answer, refine it, or replace it.\n\n"
        "{peers}\n\n"
        "Produce your updated final answer now."
    ),
    "peer_block": "--- Peer response from {agent} (round {prev}) ---\n{reply}",
    "peer_join": "\n\n",
    "no_peers": "(no peer responses available from the previous round)",
}


def _agent_scaling_round(n: int, m: int, peers: str) -> str:
    return (
        f"Debate round {n} of {m}.\n\n"
        "Below are your peers' answers from the previous round. Read them carefully. "
        "Identify points where you agree, points where they erred, and points where "
        "you missed something. Then produce your updated final answer for this round. "
        "You may defend your previous answer, refine it, or replace it.\n\n"
        f"{peers}\n\n"
        "Produce your updated final answer now."
    )


def test_agent_scaling_decentralized_is_a_parameter_set() -> None:
    peers = ["agent_1", "agent_2", "agent_3"]
    d = driver(DeterministicStagedDebatePlugin, peers, params={**AGENT_SCALING_DECENTRALIZED, "rounds": 3})
    d.start("T")
    assert d.calls[0].task.startswith("Round 1: produce your best candidate answer to the task independently. ")
    for agent in peers:
        d.reply(agent, f"{agent}-r1")
    block = "--- Peer response from {} (round {}) ---\n{}"
    second = {c.agent: c.task for c in d.calls[3:]}
    assert second["agent_1"] == _agent_scaling_round(
        2, 3, block.format("agent_2", 1, "agent_2-r1") + "\n\n" + block.format("agent_3", 1, "agent_3-r1")
    )
    assert second["agent_3"] == _agent_scaling_round(
        2, 3, block.format("agent_1", 1, "agent_1-r1") + "\n\n" + block.format("agent_2", 1, "agent_2-r1")
    )
    for agent in peers:
        d.reply(agent, f"{agent}-r2")
    third = {c.agent: c.task for c in d.calls[6:]}
    assert third["agent_2"] == _agent_scaling_round(
        3, 3, block.format("agent_1", 2, "agent_1-r2") + "\n\n" + block.format("agent_3", 2, "agent_3-r2")
    )
    for agent, text in {"agent_1": "x", "agent_2": "y", "agent_3": "y"}.items():
        d.reply(agent, text)
    assert d.answer == "y"


def test_agent_scaling_without_peer_replies_says_so() -> None:
    d = driver(DeterministicStagedDebatePlugin, ["agent_1"], params={**AGENT_SCALING_DECENTRALIZED, "rounds": 2})
    d.start("T")
    d.reply("agent_1", "only")
    assert d.calls[1].task == _agent_scaling_round(2, 2, "(no peer responses available from the previous round)")
