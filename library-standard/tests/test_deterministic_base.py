#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The deterministic pattern base through the real kernel: turn state, replies by agent, peers, votes."""

from __future__ import annotations

import asyncio

import pytest
from dp_kernel_driver import driver
from mas.library.standard.plugins.design_patterns import utils as utils_mod
from mas.library.standard.plugins.design_patterns.linear import DeterministicLinearPlugin
from mas.library.standard.plugins.design_patterns.parallel import DeterministicParallelPlugin
from mas.library.standard.plugins.design_patterns.single import DeterministicSingleAgentPlugin
from mas.library.standard.plugins.design_patterns.utils import majority_vote, normalize_answer
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.state import DpState
from mas.runtime.schema.egress import RaiseBoundaryError
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived


def test_a_checkpoint_restored_mid_turn_into_a_new_plugin_finishes_the_turn() -> None:
    # Kills: the turn state (participants, task, progress) on the plugin instance: a kernel restored with a new
    # instance ended the turn with "no participants".
    d = driver(DeterministicParallelPlugin, ["a", "b"])
    d.start("What is 2+2?")
    assert [c.agent for c in d.open] == ["a", "b"]
    restored = d.restored()
    restored.reply("a", "4")
    restored.reply("b", "four")
    assert restored.answer == "=== a ===\n4\n\n=== b ===\nfour"


def test_a_step_rolled_back_by_the_kernel_leaves_no_progress_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    # Kills: progress kept on the plugin: the kernel undid the failed step, the pattern still believed it had
    # sent the batch, and the retried step answered without asking anyone.
    real = utils_mod.schedule_parallel_tools_egress
    failures = [asyncio.CancelledError()]

    def once(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(utils_mod, "schedule_parallel_tools_egress", once)
    d = driver(DeterministicParallelPlugin, ["a", "b"])
    with pytest.raises(asyncio.CancelledError):
        d.start("q")
    assert d.kernel.q.dp == DpState.CTX_BUILD and not d.calls  # the step was undone
    d.feed(CtxAssemblyComplete(collect_id="u1"))
    assert [c.agent for c in d.open] == ["a", "b"]
    d.reply("a", "x")
    d.reply("b", "y")
    assert d.answer == "=== a ===\nx\n\n=== b ===\ny"


def test_replies_are_attributed_by_agent_with_their_outcome() -> None:
    # Kills: replies read by position (an ERROR row dropped shifted every later answer onto the wrong agent) and a
    # failed call (a TOOL_RESULT with a failure class) read as an answer.
    d = driver(DeterministicParallelPlugin, ["a", "b", "c"])
    d.start("q")
    d.reply("c", "C")  # out of order on purpose
    d.reply("a", "peer down", failure_class="unavailable")
    d.reply("b", "crashed", response_kind="ERROR")
    assert d.answer == "=== a (failure) ===\npeer down\n\n=== b (failure) ===\ncrashed\n\n=== c ===\nC"


class _Block:
    def __init__(self, *names: str) -> None:
        self.names = names

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op == "TOOL_CALL" and any(intent.tool_name.endswith(n) for n in self.names):
            return GovDecision.BLOCK, "block", f"{intent.tool_name} is not allowed"
        return GovDecision.ALLOW, "allow", "ok"


def test_a_refused_call_is_a_refusal_not_an_answer() -> None:
    d = driver(DeterministicParallelPlugin, ["a", "b"], egress_governance_plugin=_Block("_a"))
    d.start("q")
    d.reply("b", "B")
    assert d.answer == "=== a (refusal) ===\ndelegate_to_a is not allowed\n\n=== b ===\nB"


def test_a_batch_with_every_call_denied_ends_without_a_model_call() -> None:
    # Kills: the kernel asking the entry agent's model after an all-denied batch, for a pattern with no model loop.
    d = driver(DeterministicParallelPlugin, ["a", "b"], egress_governance_plugin=_Block("_a", "_b"))
    d.start("q")
    assert d.model_calls == 0 and not d.calls
    assert d.answer == (
        "=== a (refusal) ===\ndelegate_to_a is not allowed\n\n=== b (refusal) ===\ndelegate_to_b is not allowed"
    )
    assert d.kernel.q.dp == DpState.IDLE


def test_linear_gives_every_later_agent_the_question_and_the_previous_answer() -> None:
    # Kills: the second agent receiving only the first agent's answer (the user's question was lost).
    d = driver(DeterministicLinearPlugin, ["a", "b"])
    d.start("What is 2+2?")
    d.reply("a", "draft")
    assert d.calls[1].task == "What is 2+2?\n\nThe previous agent (a) answered:\ndraft"
    d.reply("b", "final")
    assert d.answer == "final"


def test_linear_handoff_is_a_param_and_a_failed_stage_ends_the_chain() -> None:
    d = driver(DeterministicLinearPlugin, ["a", "b", "c"], params={"handoff": "{answer} | {task}"})
    d.start("Q")
    d.reply("a", "A")
    assert d.calls[1].task == "A | Q"
    d.reply("b", "gone", response_kind="ERROR")
    assert [c.agent for c in d.calls] == ["a", "b"]
    assert d.answer == "=== a ===\nA\n\n=== b (failure) ===\ngone"


def test_an_unknown_param_or_placeholder_ends_the_turn_with_a_plugin_error() -> None:
    for params in ({"handof": "x"}, {"handoff": "{question}"}):
        d = driver(DeterministicLinearPlugin, ["a"], params=params)
        d.feed(UserInputReceived(user_turn_id="u1", text="q"))
        out = d.kernel.transition(CtxAssemblyComplete(collect_id="u1"))
        assert [s.code for s in out.egress if isinstance(s, RaiseBoundaryError)] == ["PLUGIN_ERROR"], params
        assert not d.calls


def test_single_returns_a_failure_labelled_not_as_the_answer() -> None:
    d = driver(DeterministicSingleAgentPlugin, ["a"])
    d.start("q")
    d.reply("a", "boom", failure_class="application")
    assert d.answer == "=== a (failure) ===\nboom"


def test_a_peer_the_spec_or_the_running_spec_disabled_is_not_a_participant() -> None:
    # Kills: participants taken from the declared peers only, so a disabled peer was asked and its refusal
    # counted as an answer.
    d = driver(DeterministicParallelPlugin, ["a", {"id": "b", "enabled": False}, "c"])
    d.kernel.set_running_spec({"communication": {"peers": ["a", "b", {"id": "c", "enabled": False}]}})
    d.start("q")
    assert [c.agent for c in d.calls] == ["a"]


def test_majority_vote_compares_normalized_answers_and_a_tie_goes_to_the_first_seen() -> None:
    assert normalize_answer("  The  Answer\n is 4 ") == "the answer is 4"
    assert majority_vote(["Paris", "paris ", "London"]) == "Paris"  # returned as first written
    assert majority_vote(["b", "a", "a", "b"]) == "b"  # tie: first seen
    assert majority_vote(["x"]) == "x"
    assert majority_vote([]) is None
