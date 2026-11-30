#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``deterministic_adversarial_debate``: Liang et al. 2023 (arXiv:2305.19118) through the real kernel."""

from __future__ import annotations

import json

import pytest
from dp_kernel_driver import driver
from mas.library.standard.plugins.design_patterns import adversarial_debate as mod
from mas.library.standard.plugins.design_patterns.adversarial_debate import DeterministicAdversarialDebatePlugin
from mas.runtime.schema.egress import RaiseBoundaryError
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived

PEERS = ["aff", "neg", "mod"]


def _verdict(answer: str, preference: str = "Yes") -> str:
    return json.dumps({"Whether there is a preference": preference, "Supported Side": "Affirmative", "answer": answer})


def _start(params: dict | None = None, peers: list[str] = PEERS):
    d = driver(DeterministicAdversarialDebatePlugin, peers, params=params)
    d.start("What is 2+2?")
    return d


def _refused(peers: list, params: dict | None) -> str:
    d = driver(DeterministicAdversarialDebatePlugin, peers, params=params)
    d.feed(UserInputReceived(user_turn_id="u1", text="q"))
    out = d.kernel.transition(CtxAssemblyComplete(collect_id="u1"))
    errors = [s for s in out.egress if isinstance(s, RaiseBoundaryError)]
    assert [e.code for e in errors] == ["PLUGIN_ERROR"] and not d.calls
    return errors[0].message


def test_first_messages_are_the_reference_prompts() -> None:
    d = _start()
    assert [(c.agent, c.task) for c in d.calls] == [("aff", "What is 2+2?")]  # the base answer
    d.reply("aff", "4")
    meta = mod.DEFAULT_PLAYER_META.format(task="What is 2+2?")
    assert d.calls[-1].agent == "aff"
    assert (
        d.calls[-1].task == f"{meta}\n\nYou think the correct answer is: 4 Restate the answer and provide your reasons."
    )
    d.reply("aff", "It is 4 because...")
    assert d.calls[-1].agent == "neg"
    assert d.calls[-1].task == (
        f"{meta}\n\nIt is 4 because...\n\nYou disagree with my answer. Provide your answer and reasons."
    )
    d.reply("neg", "It is 5")
    assert d.calls[-1].agent == "mod"
    assert d.calls[-1].task.startswith("You are a moderator.")
    assert "Now the first round of debate for both sides has ended." in d.calls[-1].task
    assert "Affirmative side arguing:\nIt is 4 because...\n\nNegative side arguing: It is 5\n\n" in d.calls[-1].task
    assert '"answer": ""}' in d.calls[-1].task


def test_preference_ends_the_debate_with_the_json_answer() -> None:
    d = _start()
    for agent, text in (("aff", "4"), ("aff", "A1"), ("neg", "N1"), ("mod", _verdict("four"))):
        d.reply(agent, text)
    assert d.answer == "four"
    assert [c.agent for c in d.calls] == ["aff", "aff", "neg", "mod"]


def test_no_preference_runs_the_next_round_with_the_opponents_last_message() -> None:
    d = _start({"rounds": 2})
    for agent, text in (("aff", "4"), ("aff", "A1"), ("neg", "N1"), ("mod", _verdict("", "No"))):
        d.reply(agent, text)
    assert (d.calls[-1].agent, d.calls[-1].task) == (
        "aff",
        "N1\n\nDo you agree with my perspective? Please provide your reasons and answer.",
    )
    d.reply("aff", "A2")
    assert (d.calls[-1].agent, d.calls[-1].task) == (
        "neg",
        "A2\n\nDo you agree with my perspective? Please provide your reasons and answer.",
    )
    d.reply("neg", "N2")
    assert "Now the second round" in d.calls[-1].task and "Affirmative side arguing:\nA2" in d.calls[-1].task
    d.reply("mod", _verdict("five"))
    assert d.answer == "five"


def test_exhausted_rounds_ask_the_judge_for_candidates_then_the_final_answer() -> None:
    d = _start({"rounds": 2})
    for agent, text in (("aff", "4"), ("aff", "A1"), ("neg", "N1"), ("mod", _verdict("", "No"))):
        d.reply(agent, text)
    for agent, text in (("aff", "A2"), ("neg", "N2"), ("mod", _verdict("", "No"))):
        d.reply(agent, text)
    last1 = d.calls[-1]
    assert last1.agent == "mod"
    # as in the reference, the candidates are each side's FIRST-round answers
    assert last1.task == (
        "Affirmative side arguing: A1\n\nNegative side arguing: N1\n\n"
        "Now, what answer candidates do we have? Present them without reasons."
    )
    assert d.answer is None
    d.reply("mod", "A: 4. B: 5.")
    assert d.calls[-1].agent == "mod" and d.calls[-1].task.startswith("Therefore, what is the correct answer")
    d.reply("mod", json.dumps({"Reason": "r", "answer": "four"}))
    assert d.answer == "four"
    assert len(d.calls) == 1 + 3 * 2 + 2


@pytest.mark.parametrize("bad", ["not json", "[1]", '{"answer": 3}', '{"no": "answer"}'])
def test_a_malformed_moderator_reply_is_no_preference(bad: str) -> None:
    d = _start({"rounds": 2})
    for agent, text in (("aff", "4"), ("aff", "A1"), ("neg", "N1"), ("mod", bad)):
        d.reply(agent, text)
    assert d.answer is None and d.calls[-1].agent == "aff" and len(d.calls) == 5


def test_a_final_reply_that_is_not_json_is_returned_as_written() -> None:
    d = _start({"rounds": 1})
    for agent, text in (("aff", "4"), ("aff", "A1"), ("neg", "N1"), ("mod", "dunno"), ("mod", "cands")):
        d.reply(agent, text)
    d.reply("mod", "plain text verdict")
    assert d.answer == "plain text verdict"


def test_roles_default_to_the_last_peer_as_judge_and_can_be_named() -> None:
    d = _start({"rounds": 1}, peers=["x", "y", "z"])
    d.reply("x", "4")
    d.reply("x", "A1")
    assert d.calls[-1].agent == "y"
    d.reply("y", "N1")
    assert d.calls[-1].agent == "z"
    named = {"debaters": ["z", "x"], "judge": "y"}
    d = _start({"rounds": 1, **named}, peers=["x", "y", "z", "w"])
    assert d.calls[0].agent == "z"
    d.reply("z", "4")
    d.reply("z", "A1")
    assert d.calls[-1].agent == "x"
    d.reply("x", "N1")
    assert d.calls[-1].agent == "y"
    d = _start({"rounds": 1, "debaters": ["x", "y"]}, peers=["x", "y", "j"])  # the one peer left is the judge
    d.reply("x", "4")
    d.reply("x", "A1")
    d.reply("y", "N1")
    assert d.calls[-1].agent == "j"


def test_three_debaters_speak_in_turn_and_the_moderator_sees_all_the_negative_replies() -> None:
    peers = ["a", "b", "c", "j"]
    d = _start({"rounds": 2}, peers=peers)
    d.reply("a", "base")
    d.reply("a", "A1")
    assert d.calls[-1].agent == "b" and "A1\n\nYou disagree with my answer." in d.calls[-1].task
    d.reply("b", "B1")
    assert d.calls[-1].agent == "c" and "B1\n\nYou disagree with my answer." in d.calls[-1].task  # the one before it
    d.reply("c", "C1")
    mod = d.calls[-1]
    assert mod.agent == "j" and "There will be three debaters" in mod.task
    assert "Affirmative side arguing:\nA1\n\nNegative side arguing: B1\n\nC1\n\n" in mod.task
    d.reply("j", _verdict("", "No"))
    assert d.calls[-1].agent == "a"  # round 2: the affirmative answers the last debater of round 1
    assert d.calls[-1].task == "C1\n\nDo you agree with my perspective? Please provide your reasons and answer."
    d.reply("a", "A2")
    assert d.calls[-1].agent == "b" and d.calls[-1].task.startswith("A2\n\nDo you agree")
    d.reply("b", "B2")
    assert d.calls[-1].agent == "c" and d.calls[-1].task.startswith("B2\n\nDo you agree")
    d.reply("c", "C2")
    assert d.calls[-1].agent == "j" and "second round" in d.calls[-1].task
    d.reply("j", _verdict("", "No"))  # rounds are over: candidates, then the final JSON
    assert d.calls[-1].agent == "j" and "A1" in d.calls[-1].task and "B1\n\nC1" in d.calls[-1].task
    d.reply("j", "candidates")
    d.reply("j", json.dumps({"Reason": "r", "answer": "final"}))
    assert d.answer == "final"


def test_three_debaters_a_preference_ends_the_debate() -> None:
    d = _start({"rounds": 3}, peers=["a", "b", "c", "j"])
    for agent, reply in (("a", "base"), ("a", "A"), ("b", "B"), ("c", "C")):
        d.reply(agent, reply)
    d.reply("j", _verdict("42"))
    assert d.answer == "42" and [c.agent for c in d.calls] == ["a", "a", "b", "c", "j"]


def test_roles_are_refused_when_they_cannot_be_resolved() -> None:
    assert "at least 2 debaters" in _refused(["a", "b"], None)
    assert "params.judge must name" in _refused(["a", "b", "c", "d"], {"debaters": ["a", "b"]})
    assert "not an agent" in _refused(PEERS, {"judge": "zz"})
    assert "not an agent" in _refused(PEERS, {"debaters": ["aff", "zz"], "judge": "mod"})
    assert "different agents" in _refused(PEERS, {"debaters": ["aff", "aff"], "judge": "mod"})
    assert "at least 2 debaters" in _refused(PEERS, {"debaters": ["aff"], "judge": "mod"})
    assert "params.debaters must be a list" in _refused(PEERS, {"debaters": "aff"})
    assert "params.rounds" in _refused(PEERS, {"rounds": 11})


def test_a_prompt_with_an_unknown_placeholder_is_refused() -> None:
    assert "params.negative_prompt" in _refused(PEERS, {"negative_prompt": "{nope}"})


def test_a_peer_that_fails_ends_the_turn_with_its_failure() -> None:
    d = _start()
    d.reply("aff", "4")
    d.reply("aff", "A1")
    d.reply("neg", "crashed", response_kind="ERROR")
    assert d.answer == "=== neg (failure) ===\ncrashed"
    assert [c.agent for c in d.calls] == ["aff", "aff", "neg"]
