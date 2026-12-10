#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""How a turn ends, in real ``mas-ctl run-mas`` runs: a termination of the agent's own, or its default action.

Offline: the model is a fake. Each agent follows a plan, one step per model call of its turn: a tool call or a text.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fake_openai import FakeOpenAI, text, tool_call
from tutorial_support import run_cli


def _write(folder: Path, agents: dict[str, str], mas: str = "") -> None:
    """``agents`` maps an agent id to the yaml of its ``spec`` beyond its role."""
    for agent, extra in agents.items():
        (folder / "agents" / agent).mkdir(parents=True)
        (folder / "agents" / agent / "agent.yaml").write_text(
            f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {agent}}}\n"
            f"spec:\n  description: The {agent}.\n  context:\n    role: |\n      You are the {agent}.\n{extra}"
        )
    rows = "\n".join(f"      - {{id: {a}, ref: agents/{a}/agent.yaml}}" for a in agents)
    (folder / "mas.yaml").write_text(
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: t, version: '0.1.0'}\nintent: {summary: Turn ends.}\n"
        f"spec:\n  agency:\n    agents:\n{rows}\n{mas}"
    )


def _run(folder: Path, plans: dict[str, list[Any]]) -> tuple[Any, list[str], dict[str, list[str]]]:
    """Run the MAS on ``go``. Returns the process, the agents in the order their turns started, and what each agent
    was told back by its tools."""
    turns: list[str] = []
    results: dict[str, list[str]] = {}

    def script(body: dict[str, Any]) -> dict[str, Any]:
        system = " ".join(str(m.get("content")) for m in body["messages"] if m["role"] == "system")
        who = re.search(r"You are the (\w+)", system).group(1)  # type: ignore[union-attr]
        messages = body["messages"]
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        tools = [m for m in messages[last_user:] if m["role"] == "tool"]
        if not tools:
            turns.append(who)
        else:
            results.setdefault(who, []).append(str(tools[-1].get("content")))
        plan = plans.get(who, [])
        step = plan[len(tools)] if len(tools) < len(plan) else f"{who} done"
        if isinstance(step, str):
            return text(step)
        name, args = step
        return tool_call(name, args, call_id=f"call-{len(tools)}")

    with FakeOpenAI(script) as fake:
        done = run_cli(["mas-ctl", "run-mas", "mas.yaml", "-q", "go"], cwd=folder, timeout=120, extra_env=fake.env())
    return done, turns, results


FIXED = "  turn_end: {params: {end: {call: send, with: {to: b, end: true}}}}\n"
PEERS = "  communication:\n    peers: [{id: b, delegate: false}, {id: c, delegate: false}]\n"
SEND = PEERS + "    send_api: [{type: send}]\n"
PASS = PEERS + "    send_api: [{type: send, mode: pass}]\n"
PASS_ON = "{call: send, with: {end: true}}"
RING = "  topology: ring\n"
RING_END = (
    "  turn_end: {{params: {{end: {{call: send, with: {{end: true}}}}, "
    "error: {{call: send, with: {{to: user, end: true}}}}, {bound}}}}}\n"
)
REPLY = "  communication:\n    send_api: [{type: reply, to: [user]}]\n"


def _three(tmp_path: Path, a: str) -> None:
    _write(tmp_path, {"a": a, "b": "  turn_end: {params: {}}\n", "c": "  turn_end: {params: {}}\n"})


def test_no_turn_end_runs_the_entry_turn_as_before(tmp_path: Path) -> None:
    _write(tmp_path, {"a": "", "b": ""})
    done, turns, _ = _run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    assert turns == ["a"] and "a done" in done.stdout


def test_the_default_termination_hands_the_answer_on(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + SEND)
    done, turns, _ = _run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "b"]


def test_a_send_with_the_end_marker_is_the_termination(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + SEND)
    done, turns, results = _run(tmp_path, {"a": [("send", {"to": "c", "message": "yours", "end": True})]})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "c"]  # the default (to b) does not run


def test_an_end_that_cannot_be_addressed_is_refused_and_sends_nothing(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + SEND)
    done, turns, results = _run(tmp_path, {"a": [("send", {"message": "", "end": True})]})
    assert done.returncode == 0, done.stderr
    assert results["a"] == ["[send] more than one address: name one in `to`"]
    assert turns == ["a", "b"]  # nothing ended the turn: the default hands the answer to b


def test_an_informational_send_does_not_end_the_turn(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + SEND)
    done, turns, _ = _run(tmp_path, {"a": [("send", {"to": "c", "message": "fyi"})]})
    assert done.returncode == 0, done.stderr
    assert sorted(turns) == ["a", "b", "c"]  # c is informed, and the default still hands the answer to b


def test_in_pass_mode_every_send_is_the_termination(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + PASS)
    done, turns, _ = _run(tmp_path, {"a": [("send", {"to": "c", "message": "yours"})]})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "c"]


def test_a_turn_that_passed_its_token_makes_no_more_model_calls(tmp_path: Path) -> None:
    """Kills: the model called again after the send that ended its turn (db ran query_db twice after it)."""
    _three(tmp_path, FIXED + SEND)
    plan = [
        ("send", {"to": "c", "message": "yours", "end": True}),
        ("send", {"to": "b", "message": "and yours", "end": True}),
        ("send", {"to": "b", "message": "fyi"}),
    ]
    done, turns, results = _run(tmp_path, {"a": plan})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "c"]
    assert "a" not in results  # a's model never saw the result of its send: it was not called again


def test_reply_is_a_termination_by_nature(tmp_path: Path) -> None:
    _three(tmp_path, FIXED + REPLY)
    done, turns, _ = _run(tmp_path, {"a": [("reply", {"message": "the answer"})]})
    assert done.returncode == 0, done.stderr
    assert turns == ["a"] and "the answer" in done.stdout


def test_a_delegation_answers_its_caller_and_cannot_also_pass_the_token(tmp_path: Path) -> None:
    caller = "  communication:\n    peers: [{id: b}]\n"
    delegate = FIXED.replace("to: b", "to: c") + SEND.replace("{id: b, delegate: false}, ", "")
    _write(tmp_path, {"a": caller, "b": delegate, "c": "  turn_end: {params: {}}\n"})
    plans = {
        "a": [("delegate_to_b", {"task": "do it"}), "a got it"],
        "b": [("send", {"to": "c", "message": "x", "end": True}), "b result"],
    }
    done, turns, results = _run(tmp_path, plans)
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "b"]  # c never runs: the answer went back to a
    assert "answers the agent that delegated it" in results["b"][0]
    assert "b result" in results["a"][0] and "a got it" in done.stdout


def test_a_ring_where_every_agent_passes_the_token_itself_stops_at_its_bound(tmp_path: Path) -> None:
    own = "  communication:\n    send_api: [{type: send, mode: pass}]\n" + RING_END.format(bound="max_turns: 2")
    _write(tmp_path, {"a": own, "b": own}, RING)
    plans = {"a": [("send", {"to": "b", "message": "a says"})], "b": [("send", {"to": "a", "message": "b says"})]}
    done, turns, _ = _run(tmp_path, plans)
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "b", "a", "b"]
    assert done.stdout.rstrip().endswith("b says")  # the last answer, as it reached a, goes to the user


def test_a_long_ring_runs_to_its_bound(tmp_path: Path) -> None:
    ends = RING_END.format(bound="max_turns: 10")
    _write(tmp_path, {"a": ends, "b": ends}, RING)
    done, turns, _ = _run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "b"] * 10


def test_a_reply_call_in_the_users_turn_answers_once(tmp_path: Path) -> None:
    _write(tmp_path, {"a": "  turn_end: {params: {end: {call: reply}}}\n", "b": ""})
    done, turns, _ = _run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    assert turns == ["a"] and done.stdout.count("a done") == 1  # the turn's result is the answer, said once


def test_a_pipeline_hands_the_answer_down_and_its_last_agent_answers_the_user(tmp_path: Path) -> None:
    down = f"  turn_end: {{params: {{end: {PASS_ON}}}}}\n"
    last = "  turn_end: {params: {end: {call: send, with: {to: user, end: true}}}}\n"
    _write(tmp_path, {"a": down, "b": down, "c": last}, "  topology: pipeline\n")
    done, turns, _ = _run(tmp_path, {})
    assert done.returncode == 0, done.stderr
    assert turns == ["a", "b", "c"]
    assert done.stdout.count("c done") == 2  # c's turn, and its answer in the user's mailbox
