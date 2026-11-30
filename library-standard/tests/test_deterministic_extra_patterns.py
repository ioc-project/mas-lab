#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The extra deterministic patterns through the real kernel: roles by name, replies by agent, prompts as params."""

from __future__ import annotations

import importlib

import pytest
from dp_kernel_driver import driver
from mas.library.standard.plugins.design_patterns.staged_debate import DeterministicStagedDebatePlugin
from mas.library.standard.plugins.design_patterns.supervised import DeterministicSupervisedPlugin
from mas.library.standard.plugins.design_patterns.verifier import DeterministicVerifierPlugin
from mas.library.standard.plugins.design_patterns.voting import DeterministicVotingPlugin
from mas.runtime.registry import get_registry
from mas.runtime.schema.egress import RaiseBoundaryError
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived

_MOVED = (
    ("deterministic_voting", "DeterministicVotingPlugin", "mas.library.standard.plugins.design_patterns.voting"),
    (
        "deterministic_staged_debate",
        "DeterministicStagedDebatePlugin",
        "mas.library.standard.plugins.design_patterns.staged_debate",
    ),
    (
        "deterministic_adversarial_debate",
        "DeterministicAdversarialDebatePlugin",
        "mas.library.standard.plugins.design_patterns.adversarial_debate",
    ),
    (
        "deterministic_supervised",
        "DeterministicSupervisedPlugin",
        "mas.library.standard.plugins.design_patterns.supervised",
    ),
    (
        "deterministic_verifier",
        "DeterministicVerifierPlugin",
        "mas.library.standard.plugins.design_patterns.verifier",
    ),
)


def test_registry_resolves_the_moved_patterns_from_library_standard() -> None:
    registry = get_registry()
    for name, class_name, module in _MOVED:
        info = registry.resolve_by_type("design_pattern", name)
        assert info is not None, name
        assert info.class_name == class_name
        assert info.module == module
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mas.library.lab.plugins.design_patterns")


def _refused(plugin_cls: type, peers: list, params: dict | None) -> str:
    d = driver(plugin_cls, peers, params=params)
    d.feed(UserInputReceived(user_turn_id="u1", text="q"))
    out = d.kernel.transition(CtxAssemblyComplete(collect_id="u1"))
    errors = [s for s in out.egress if isinstance(s, RaiseBoundaryError)]
    assert [e.code for e in errors] == ["PLUGIN_ERROR"] and not d.calls
    return errors[0].message


# --- turn scope ---


def test_a_second_turn_votes_on_its_own_answers_only() -> None:
    d = driver(DeterministicVotingPlugin, ["a", "b"])
    d.start("one")
    d.reply("a", "old")
    d.reply("b", "old")
    assert d.answer == "old"
    d.start("two", turn="u2")
    d.reply("a", "new")
    d.reply("b", "New ")
    assert d.answer == "new"


def test_voting_counts_answers_only() -> None:
    d = driver(DeterministicVotingPlugin, ["a", "b", "c"])
    d.start("q")
    d.reply("a", "blocked text", failure_class="application")
    d.reply("b", "blocked text", failure_class="application")
    d.reply("c", "real")
    assert d.answer == "real"


# --- supervised ---


def test_supervised_labels_each_worker_by_name_also_when_one_fails() -> None:
    # Kills: worker outputs labelled by position after the failed reply was dropped
    # ("Worker 1 (a): B-answer" when a failed and b answered).
    d = driver(DeterministicSupervisedPlugin, ["a", "boss", "b"], params={"supervisor": "boss"})
    d.start("Task?")
    assert sorted(c.agent for c in d.open) == ["a", "b"]
    d.reply("a", "a crashed", response_kind="ERROR")
    d.reply("b", "B-answer")
    review = d.calls[-1]
    assert review.agent == "boss"
    assert "=== a (failure) ===\na crashed\n\n=== b ===\nB-answer" in review.task
    assert "Task: Task?" in review.task
    d.reply("boss", "synthesis")
    assert d.answer == "synthesis"


def test_supervised_review_prompt_is_a_param() -> None:
    d = driver(
        DeterministicSupervisedPlugin,
        ["w", "s"],
        params={"supervisor": "s", "review_prompt": "{count}|{task}|{outputs}"},
    )
    d.start("T")
    d.reply("w", "W")
    assert d.calls[-1].task == "1|T|=== w ===\nW"


def test_supervised_defaults_to_the_last_peer_as_supervisor() -> None:
    d = driver(DeterministicSupervisedPlugin, ["w", "s"])
    d.start("T")
    assert [c.agent for c in d.calls] == ["w"]
    d.reply("w", "W")
    assert d.calls[-1].agent == "s"


def test_supervised_needs_a_supervisor_named_among_the_peers_and_a_worker() -> None:
    assert "not an agent" in _refused(DeterministicSupervisedPlugin, ["a", "b"], {"supervisor": "z"})
    assert "at least one worker" in _refused(DeterministicSupervisedPlugin, ["a"], {"supervisor": "a"})
    assert "uses ['x']" in _refused(
        DeterministicSupervisedPlugin, ["a", "b"], {"supervisor": "a", "review_prompt": "{x}"}
    )


def test_supervised_does_not_ask_the_supervisor_when_no_worker_answered() -> None:
    d = driver(DeterministicSupervisedPlugin, ["w", "s"], params={"supervisor": "s"})
    d.start("T")
    d.reply("w", "down", failure_class="unavailable")
    assert [c.agent for c in d.calls] == ["w"]
    assert d.answer == "=== w (failure) ===\ndown"


# --- verifier ---


def test_verifier_returns_the_proposal_with_the_verdict() -> None:
    # Kills: the verifier named by position and the answer being the verdict alone (the proposal was lost).
    d = driver(DeterministicVerifierPlugin, ["checker", "author"], params={"verifier": "checker"})
    d.start("Plan a trip")
    assert [c.agent for c in d.calls] == ["author"]
    d.reply("author", "Go to Rome")
    assert d.calls[-1].agent == "checker"
    assert "Plan a trip" in d.calls[-1].task and "Go to Rome" in d.calls[-1].task
    d.reply("checker", "Looks right")
    assert d.answer == "Proposal (author):\nGo to Rome\n\nVerification (checker):\nLooks right"


def test_verifier_defaults_to_the_first_peer_proposing_and_the_second_verifying() -> None:
    d = driver(DeterministicVerifierPlugin, ["author", "checker", "other"])
    d.start("T")
    assert [c.agent for c in d.calls] == ["author"]
    d.reply("author", "P")
    assert d.calls[-1].agent == "checker"


def test_verifier_roles_must_be_named_and_unambiguous() -> None:
    assert "params.verifier must name" in _refused(DeterministicVerifierPlugin, ["a"], None)
    assert "proposer must name" in _refused(DeterministicVerifierPlugin, ["a", "b", "c"], {"verifier": "a"})
    assert "proposer must name" in _refused(DeterministicVerifierPlugin, ["a"], {"verifier": "a"})
    assert "both 'a'" in _refused(DeterministicVerifierPlugin, ["a", "b"], {"verifier": "a", "proposer": "a"})


def test_verifier_does_not_verify_a_failed_proposal() -> None:
    d = driver(DeterministicVerifierPlugin, ["a", "b"], params={"verifier": "b"})
    d.start("q")
    d.reply("a", "timeout", response_kind="ERROR")
    assert [c.agent for c in d.calls] == ["a"]
    assert d.answer == "=== a (failure) ===\ntimeout"


def test_verifier_prompts_are_params() -> None:
    d = driver(
        DeterministicVerifierPlugin,
        ["p", "v", "x"],
        params={"verifier": "v", "proposer": "p", "verify_prompt": "check {proposal}", "result": "{verdict}"},
    )
    d.start("q")
    d.reply("p", "P")
    assert d.calls[-1].task == "check P"
    d.reply("v", "ok")
    assert d.answer == "ok"


# --- staged debate ---


def test_debate_shows_each_agent_only_the_other_agents_answers() -> None:
    # Kills: the round-2 prompt listing the agent's own answer among the "peer" answers, by position.
    d = driver(DeterministicStagedDebatePlugin, ["a", "b", "c"])
    d.start("Q")
    d.reply("a", "A1")
    d.reply("b", "B1")
    d.reply("c", "C1")
    second = {c.agent: c.task for c in d.calls[3:]}
    assert set(second) == {"a", "b", "c"}
    assert "```B1```" in second["a"] and "```C1```" in second["a"]
    assert "```A1```" not in second["a"]
    assert "```A1```" in second["b"] and "```B1```" not in second["b"]
    d.reply("a", "x")
    d.reply("b", "X ")
    d.reply("c", "y")
    assert d.answer == "x"


def test_debate_takes_every_peer_the_spec_names() -> None:
    peers = [f"p{i}" for i in range(5)]
    d = driver(DeterministicStagedDebatePlugin, peers, params={"rounds": 1})
    d.start("Q")
    assert [c.agent for c in d.calls] == peers
    for p in peers:
        d.reply(p, "same")
    assert d.answer == "same"


@pytest.mark.parametrize("rounds", [1, 3])
def test_debate_rounds_are_a_param(rounds: int) -> None:
    d = driver(DeterministicStagedDebatePlugin, ["a", "b"], params={"rounds": rounds})
    d.start("Q")
    for r in range(rounds):
        assert len(d.calls) == 2 * (r + 1)
        d.reply("a", f"a{r}")
        d.reply("b", "same")
    assert len(d.calls) == 2 * rounds and d.answer == f"a{rounds - 1}"  # tie: the first seen wins


def test_debate_votes_on_the_extracted_answer_and_gives_each_agent_its_full_previous() -> None:
    answer = r"FINAL ANSWER:\s*(.+)"
    d = driver(
        DeterministicStagedDebatePlugin,
        ["a", "b"],
        params={"answer": answer, "debate_prompt": "{task}|{own}|{peers}"},
    )
    d.start("Q")
    d.reply("a", "I searched.\nFINAL ANSWER: Paris")
    d.reply("b", "Long text\nFINAL ANSWER:  paris ")
    second = {c.agent: c.task for c in d.calls[2:]}
    assert (
        second["a"]
        == "Q|I searched.\nFINAL ANSWER: Paris|\n\n One agent solution: ```Long text\nFINAL ANSWER:  paris```"
    )
    d.reply("a", "FINAL ANSWER: Lyon")
    d.reply("b", "text FINAL ANSWER: Lyon")
    assert d.answer == "Lyon"


def test_debate_answer_must_be_a_regular_expression_with_one_group() -> None:
    assert "regular expression" in _refused(DeterministicStagedDebatePlugin, ["a", "b"], {"answer": "("})
    assert "exactly one group" in _refused(DeterministicStagedDebatePlugin, ["a", "b"], {"answer": "x"})


def test_debate_batches_of_one_turn_do_not_share_call_ids() -> None:
    # Kills: every batch a pattern sends getting call_0_<i>: two rounds of one turn had the same call ids.
    d = driver(DeterministicStagedDebatePlugin, ["a", "b"])
    d.start("Q")
    d.reply("a", "1")
    d.reply("b", "2")
    d.reply("a", "3")
    d.reply("b", "4")
    ids = [row.call_id for row in d.kernel.run.events if row.call_id]
    assert len(ids) == len(set(ids))


def test_debate_rounds_must_be_a_positive_whole_number() -> None:
    for bad in (0, "2", True):
        assert "params.rounds" in _refused(DeterministicStagedDebatePlugin, ["a", "b"], {"rounds": bad})
