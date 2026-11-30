#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Orchestrated rounds (centralized architecture of agent-scaling) through the real kernel."""

from __future__ import annotations

import json

from dp_kernel_driver import Driver, driver
from mas.library.standard.plugins.design_patterns.orchestrated_rounds import DeterministicOrchestratedRoundsPlugin
from mas.runtime.schema.egress import RaiseBoundaryError
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived

PEERS = ["boss", "w1", "w2"]
LONG = "a finding that is longer than twenty characters"
PLAN = json.dumps(
    {
        "subtasks": [
            {"agent_id": "agent_1", "objective": "obj one", "focus": "focus one"},
            {"agent_id": "agent_2", "objective": "obj two", "focus": "focus two"},
        ]
    }
)


def _d(peers: list[str] = PEERS, **params) -> Driver:
    return driver(DeterministicOrchestratedRoundsPlugin, peers, params=params or None)


def _planned(d: Driver, plan: str = PLAN) -> None:
    d.start("Task?")
    d.reply("boss", plan)


def _round(d: Driver, findings: tuple[str, str] = (LONG, LONG)) -> None:
    """Answer the two coordination calls, then the parallel batch."""
    d.reply("boss", "guidance for w1 is here")
    d.reply("boss", "guidance for w2 is here")
    d.reply("w1", findings[0])
    d.reply("w2", findings[1])


def _refused(peers: list[str], params: dict | None) -> str:
    d = driver(DeterministicOrchestratedRoundsPlugin, peers, params=params)
    d.feed(UserInputReceived(user_turn_id="u1", text="q"))
    out = d.kernel.transition(CtxAssemblyComplete(collect_id="u1"))
    errors = [s for s in out.egress if isinstance(s, RaiseBoundaryError)]
    assert [e.code for e in errors] == ["PLUGIN_ERROR"] and not d.calls
    return errors[0].message


def test_the_plan_is_asked_of_the_lead_with_the_worker_count() -> None:
    d = _d()
    d.start("Task?")
    assert [c.agent for c in d.calls] == ["boss"]
    assert "exactly 2 distinct subtasks" in d.calls[0].task and "Task?" in d.calls[0].task


def test_plan_subtasks_reach_the_workers_with_the_guidance() -> None:
    d = _d()
    _planned(d)
    assert "obj one" in d.calls[-1].task and "focus one" in d.calls[-1].task
    d.reply("boss", "guidance for w1 is here")
    d.reply("boss", "guidance for w2 is here")
    batch = {c.agent: c.task for c in d.open}
    assert set(batch) == {"w1", "w2"}
    assert "Objective:\nobj one\nGuidance:\nguidance for w1 is here" in batch["w1"]
    assert "Objective:\nobj two\nGuidance:\nguidance for w2 is here" in batch["w2"]
    assert "Task?" in batch["w1"]


def test_an_invalid_plan_is_retried_with_the_error_then_falls_back() -> None:
    d = _d()
    d.start("Task?")
    d.reply("boss", "not json")
    assert "An error occured while parsing the output" in d.calls[-1].task and "not json" in d.calls[-1].task
    d.reply("boss", json.dumps({"subtasks": [{"agent_id": "a", "objective": "o"}]}))  # no focus
    assert "focus" in d.calls[-1].task
    d.reply("boss", "still not json")
    assert len([c for c in d.calls if c.agent == "boss"]) == 4  # 3 plan attempts, then the first coordination
    assert "Work on aspect 1 of the main task" in d.calls[-1].task
    assert "Aspect 1" in d.calls[-1].task


def test_a_plan_in_a_fence_is_read_and_missing_subtasks_are_filled() -> None:
    d = _d()
    one = {"subtasks": [{"agent_id": "x", "objective": "only", "focus": "f"}]}
    _planned(d, "```json\n" + json.dumps(one) + "\n```")
    d.reply("boss", "guidance for w1 is here")
    assert "Work on aspect 2 of the main task" in d.calls[-1].task


def test_each_round_is_one_parallel_batch_after_sequential_coordination() -> None:
    d = _d()
    _planned(d)
    assert [c.agent for c in d.open] == ["boss"]  # one coordination call at a time
    d.reply("boss", "guidance for w1 is here")
    assert [c.agent for c in d.open] == ["boss"]
    d.reply("boss", "guidance for w2 is here")
    assert sorted(c.agent for c in d.open) == ["w1", "w2"]


def test_round_one_continues_without_asking_the_lead_to_stop() -> None:
    d = _d()
    _planned(d)
    _round(d)
    last = d.calls[-1]
    assert last.agent == "boss" and "COORDINATION TASK" in last.task and "Round: 2" in last.task
    assert f"Agent w1 recent findings:\n{LONG}" in last.task
    assert f"- Agent w2: {LONG}" in last.task


def test_rounds_two_and_three_continue_on_short_findings() -> None:
    d = _d()
    _planned(d)
    _round(d)
    _round(d, ("short", ""))  # round 2: nothing longer than 20 characters in this round...
    # ...but round 1 had long findings, so the lead is asked.
    assert "STOPPING DECISION" in d.calls[-1].task
    d2 = _d()
    _planned(d2)
    _round(d2, ("short", "tiny"))
    _round(d2, ("short", "tiny"))
    assert "COORDINATION TASK" in d2.calls[-1].task and "Round: 3" in d2.calls[-1].task
    _round(d2, ("short", "tiny"))
    assert "COORDINATION TASK" in d2.calls[-1].task and "Round: 4" in d2.calls[-1].task
    _round(d2, ("short", "tiny"))  # round 4: the rule no longer applies, the lead is asked
    assert "STOPPING DECISION" in d2.calls[-1].task


def test_stop_is_the_first_word_and_continue_goes_on() -> None:
    d = _d()
    _planned(d)
    _round(d)
    _round(d)
    stop = d.calls[-1].task
    assert "Total agents: 2" in stop and f"Agent w1: {LONG}..." in stop and "{{query}}" not in stop and "Task?" in stop
    d.reply("boss", "CONTINUE - do not stop yet")
    assert "Round: 3" in d.calls[-1].task
    _round(d)
    d.reply("boss", "Stop. enough")
    assert "SYNTHESIS TASK" in d.calls[-1].task


def test_a_stop_not_at_the_start_does_not_stop() -> None:
    d = _d()
    _planned(d)
    _round(d)
    _round(d)
    d.reply("boss", "CONTINUE, I will not STOP yet")
    assert "COORDINATION TASK" in d.calls[-1].task


def test_max_rounds_ends_the_rounds_without_a_stop_question() -> None:
    d = _d(max_rounds=2)
    _planned(d)
    _round(d)
    _round(d)
    assert "SYNTHESIS TASK" in d.calls[-1].task


def test_the_synthesis_gets_all_findings_of_all_rounds_and_is_the_answer() -> None:
    d = _d(max_rounds=2)
    _planned(d)
    _round(d, ("w1 first round finding", "w2 first round finding"))
    _round(d, ("w1 second round finding", "w2 second round finding"))
    task = d.calls[-1].task
    assert task.index("- Agent w1: w1 first round finding\n- Agent w1: w1 second round finding") < task.index(
        "- Agent w2: w2 first round finding\n- Agent w2: w2 second round finding"
    )
    d.reply("boss", " final answer ")
    assert d.answer == "final answer"


def test_a_failed_worker_leaves_no_finding_and_the_round_goes_on() -> None:
    d = _d(max_rounds=1)
    _planned(d)
    d.reply("boss", "guidance for w1 is here")
    d.reply("boss", "guidance for w2 is here")
    d.reply("w1", "crashed", response_kind="ERROR")
    d.reply("w2", LONG)
    task = d.calls[-1].task
    assert f"Agent w2: {LONG}" in task and "crashed" not in task


def test_no_worker_answering_ends_the_turn_without_the_lead() -> None:
    d = _d()
    _planned(d)
    d.reply("boss", "guidance for w1 is here")
    d.reply("boss", "guidance for w2 is here")
    d.reply("w1", "x", response_kind="ERROR")
    d.reply("w2", "y", response_kind="ERROR")
    assert d.answer is not None and "w1 (failure)" in d.answer


def test_a_short_guidance_gives_the_fixed_one() -> None:
    d = _d()
    _planned(d)
    d.reply("boss", "ok")
    d.reply("boss", "ok")
    assert "Guidance:\nContinue working on: obj one" in next(c.task for c in d.open if c.agent == "w1")


def test_the_lead_defaults_to_the_first_peer_and_is_a_param() -> None:
    d = _d(["a", "b", "c"], lead="c")
    d.start("T")
    assert d.calls[0].agent == "c"
    d.reply("c", PLAN)
    assert d.calls[-1].agent == "c" and "Agent: a" in d.calls[-1].task


def test_roles_are_checked() -> None:
    assert "not an agent" in _refused(PEERS, {"lead": "zed"})
    assert "at least one worker" in _refused(["a"], None)
    assert "uses ['x']" in _refused(PEERS, {"stop_prompt": "{x}"})
    assert "max_rounds" in _refused(PEERS, {"max_rounds": 0})
