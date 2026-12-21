#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``kernel/kernel.yaml``: the tables of the lifecycle, the steer and the egress, and the kernel that runs them."""

from __future__ import annotations

import pytest
from mas.runtime.kernel import control
from mas.runtime.kernel.types import LifecycleState
from mas.runtime.machines import spec

RUNNING, PAUSED, STOPPED = LifecycleState.RUNNING, LifecycleState.PAUSED, LifecycleState.STOPPED


def step(event: str, ctrl: LifecycleState, *, resting: bool, hold_pending: bool) -> control.Move:
    return control.decide(
        event, ctrl.name.lower(), "idle" if resting else "busy", "pending" if hold_pending else "none"
    )


def test_the_table_has_its_events() -> None:
    assert control.events() == set(control.EVENTS)
    assert {"pause", "resume", "abort", "steer", "abandon", "egress", "verdict", "send", "fault"} <= set(control.EVENTS)


@pytest.mark.parametrize(
    ("event", "ctrl", "after", "out"),
    [
        ("pause", RUNNING, PAUSED, ("noop",)),
        ("pause", PAUSED, None, ()),
        ("pause", STOPPED, None, ()),
        ("resume", PAUSED, RUNNING, ()),
        ("resume", RUNNING, None, ()),
        ("resume", STOPPED, None, ()),
        ("abort", RUNNING, STOPPED, ("noop",)),
        ("abort", PAUSED, STOPPED, ("noop",)),
        ("abort", STOPPED, None, ()),
    ],
)
def test_lifecycle_rows(event: str, ctrl: LifecycleState, after: LifecycleState | None, out: tuple) -> None:
    move = step(event, ctrl, resting=True, hold_pending=False)
    assert (move.ctrl, move.out) == (after, out)


def test_a_pause_keeps_the_holds_and_an_abort_does_not() -> None:
    pause = step("pause", RUNNING, resting=False, hold_pending=True)
    abort = step("abort", RUNNING, resting=False, hold_pending=True)
    # the survey of what the call cuts off comes before the turn ends, the answers after it
    assert pause.do == ("survey_pause", "end_turn_keep_holds", "answer_pause")
    assert abort.do == ("survey_abort", "end_turn", "answer_abort")


def test_steer_rows() -> None:
    idle = step("steer", RUNNING, resting=True, hold_pending=False)
    mid = step("steer", RUNNING, resting=False, hold_pending=False)
    assert idle.do[0] == "reset_turn" and mid.do[0] == "pattern_steer"
    assert idle.out == mid.out == ("request_ctx",)
    refused = step("steer", RUNNING, resting=False, hold_pending=True)
    assert (refused.do, refused.out) == ((), ("steer_refused",))
    for ctrl in (PAUSED, STOPPED):
        assert step("steer", ctrl, resting=True, hold_pending=False)[:3] == (None, (), ())


def test_egress_rows() -> None:
    d = control.decide
    # facts: scheduled, ctrl, op, listed, hitl_blocked
    assert d("egress", "none", "running", "llm", "no", "no").out == ("noop",)
    assert d("egress", "none", "running", "llm", "no", "no").do == ()
    assert d("egress", "call", "paused", "tool", "no", "no").do == ("end_turn_keep_holds",)
    assert d("egress", "call", "stopped", "llm", "no", "no").do == ("end_turn_keep_holds",)
    assert d("egress", "call", "running", "tool", "yes", "no").do == ("claim", "skip")
    assert d("egress", "call", "running", "tool", "no", "yes").do == ("claim", "skip_after_block")
    assert d("egress", "call", "running", "llm", "no", "no").do == ("claim", "judge")
    # a blacklist only concerns a tool: the sender of the facts says "no" for the others, and the table agrees
    assert d("egress", "call", "running", "llm", "yes", "yes").do == ("claim", "judge")


def test_verdict_rows() -> None:
    d = control.decide
    assert d("verdict", "block", "tool", "left").do == ("close", "coord_blocked", "record_blocked")
    assert d("verdict", "block", "llm", "left").out == ("gov_block",)
    assert d("verdict", "terminate", "tool", "left").do[-1] == "stop_session"
    assert d("verdict", "retry", "tool", "spent").out == ("retry_exhausted",)
    assert d("verdict", "retry", "tool", "left").do[-1] == "again"
    assert d("verdict", "hitl", "tool", "left").out == ("ask_tool",)
    assert d("verdict", "hitl", "memory", "left").out == ("ask_op",)
    assert d("verdict", "failed", "llm", "left").out == ("gov_plugin_error",)
    for decision in ("allow", "log", "modify"):
        assert d("verdict", decision, "llm", "left").out == ("authorized",)
    for op in control.FACTS["op"]:
        for decision in control.FACTS["decision"]:
            for retries in control.FACTS["retries"]:
                move = d("verdict", decision, op, retries)
                assert ("authorized" in move.out) == (decision in {"allow", "log", "modify"})
    assert d("send", "log").out == ("invoke", "noop") and d("send", "allow").out == ("invoke",)
    assert d("fault", "busy").do == ("end_turn_keep_holds",) and d("fault", "idle").do == ()


def test_ingress_rows() -> None:
    d = control.decide
    assert d("ingress", "yes").out == ("noop",) and d("ingress", "no").do == ("prepare", "check")
    assert d("checked", "no").out == ("ingress_denied",) and d("checked", "yes").do == ("judge",)
    # facts: action, op, retries, kind
    assert d("judged", "allow", "llm", "left", "other").do == ("commit",)
    assert d("judged", "retry", "tool", "spent", "other").out == ("ingress_retry_exhausted",)
    assert d("judged", "retry", "tool", "left", "other").do[-1] == "bind_tool"
    assert d("judged", "retry", "memory", "left", "other").do[-1] == "reschedule_llm"  # not a tool: asks the model
    assert d("judged", "terminate", "tool", "left", "tool_result").do == ("stop_session",)
    assert d("judged", "skip", "tool", "left", "tool_result").do == ("refuse_result", "commit")
    assert d("judged", "skip", "tool", "left", "other").do == ("replace_reply", "commit")
    assert d("judged", "blacklist", "tool", "left", "tool_result").do[0] == "blacklist_tool"
    assert d("judged", "blacklist", "llm", "left", "other").do == ("replace_reply", "commit")
    assert d("judged", "failed", "tool", "left", "other").out == ("gov_plugin_error",)
    # facts: unnamed, inflight
    assert d("accept", "yes", "yes").out == ("missing_tool_name",)
    assert d("accept", "no", "yes").do == ("record", "dismiss", "settle")
    assert d("accept", "no", "no").do == ("record", "settle")
    # facts: waiting, finish, kind, queued
    assert d("settle", "yes", "preempted", "other", "no").out == ("noop",)  # a batch sibling still runs: wait
    assert d("settle", "no", "preempted", "other", "no").do[1] == "to_ctx_build"
    assert d("settle", "no", "replaced", "other", "no").do[1] == "to_idle"
    assert "clear_queue" in d("settle", "no", "done", "other", "yes").do
    assert "clear_queue" not in d("settle", "no", "done", "tool_result", "yes").do
    assert d("passed", "yes", "yes").do == ("clear_queue",) and d("passed", "no", "yes").do == ("advance",)
    assert d("passed", "no", "no").do == ("evaluate",)
    # facts: started, then
    assert d("started", "yes", "none").out == ("started",)
    assert d("started", "no", "evaluate").do == ("evaluate",) and d("started", "no", "pattern").do == ("to_pattern",)
    assert d("started", "no", "none")[:3] == (None, (), ("noop",))


def test_every_step_and_word_of_the_tables_is_carried_out_and_every_one_carried_out_is_named() -> None:
    from mas.runtime.kernel import egress_gate, hitl_step, ingress_step, orchestrator, parallel_tools  # noqa: F401
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    control.events()
    named: set[tuple[type, str]] = set()
    for event, rows in control._table.items():
        carrier = control.CARRIED[event]
        for _guards, move in rows:
            named.update((carrier, f"do_{name}") for name in move.do)
            named.update((carrier, f"say_{word}") for word in move.out)
    carriers = set(control.CARRIED.values())
    assert {"egress", "verdict", "send", "judged", "accept", "settle"} <= set(control.CARRIED)
    carried = {
        (klass, name)
        for klass in carriers
        for name in (*(f"do_{n}" for n in klass.steps), *(f"say_{w}" for w in klass.words))
    }
    # every name a row uses is a method of its carrier or a step or word the table writes itself, and every one of
    # them is used by some row of the carriers that share it (a step two carriers share is named by one of them)
    for klass, name in named:
        assert (klass, name) in carried, (klass.__name__, name)
    used = {name for _klass, name in named}
    used |= {  # a step of the table may run a step of its carrier by name (``run``)
        f"do_{action['run']}"
        for actions in safe_yaml_load(control.TABLE_FILE.read_text(encoding="utf-8"))["steps"].values()
        for action in actions
        if "run" in action
    }
    assert {name for _klass, name in carried} <= used, sorted({n for _k, n in carried} - used)


def test_a_bad_table_is_refused() -> None:
    with pytest.raises(ValueError, match="always holds"):
        control._compile({"schema": "kernel/v1", "events": {"pause": [{"when": {"ctrl": "running"}, "out": []}]}})
    with pytest.raises(ValueError, match="not a state"):
        control._compile({"schema": "kernel/v1", "events": {"pause": [{"when": {"ctrl": "gone"}}, {}]}})
    with pytest.raises(ValueError, match="does not know"):
        control._compile({"schema": "kernel/v1", "events": {"pause": [{"do": ["fly"]}]}})


def test_the_table_agrees_with_the_scheduler_spec() -> None:
    """In every state of the ``dp_scheduler`` spec, the lifecycle state after a pause, an abort or a resume is the
    table's, and a steer is refused exactly when a call is held for a human."""
    machine = spec.load("dp_scheduler")
    names = {"running": RUNNING, "paused": PAUSED, "stopped": STOPPED}
    checked = 0
    for state in machine.reachable().states:
        env = machine.env(state)
        ctrl = names[env["ctrl"]]
        for event in ("pause", "resume", "abort"):
            if event == "resume" and env["hold"] == "terminated":
                continue  # the answer that ends the session is the governance's row, not the lifecycle's
            (after, _out, _ok) = machine.run(state, event)
            move = step(event, ctrl, resting=env["phase"] == "IDLE", hold_pending=env["hold"] != "none")
            assert names[machine.env(after)["ctrl"]] is (move.ctrl or ctrl), (event, env)
            checked += 1
        if ctrl is RUNNING and env["phase"] == "AWAITING_INGRESS" and env["hold"] != "none":
            move = step("steer", ctrl, resting=False, hold_pending=True)
            assert move.out == ("steer_refused",)
    assert checked


# ---- the claims of the table (machines/claims.py) --------------------------------------------------------------------


def _data() -> dict:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    control.events()
    return safe_yaml_load(control.TABLE_FILE.read_text(encoding="utf-8"))


def _problems(**claim: object) -> list[str]:
    from mas.runtime.machines import claims

    data = _data()
    data["claims"] = {"c": claim}
    return claims.problems(data, control._compile({**data, "claims": {}}), control.EVENTS, control.FACTS)


def test_the_claims_of_the_table_hold_and_each_kind_of_claim_can_fail() -> None:
    assert control._compile(_data())  # every claim of kernel.yaml holds
    assert _problems(event="pause", when={"ctrl": "running"}, has=["survey_pause", "end_turn_keep_holds"]) == []
    assert _problems(event="pause", when={"ctrl": "running"}, has=["end_turn_keep_holds", "survey_pause"])  # an order
    assert _problems(event="pause", when={"ctrl": "running"}, lacks=["end_turn_keep_holds"])
    assert _problems(event="pause", when={"ctrl": "running"}, says=["steer_refused"])
    assert _problems(event="pause", when={"ctrl": "running"}, silent=["noop"])
    assert _problems(event="pause", when={"ctrl": ["paused", "stopped"]}, silent=["noop"]) == []  # a list, any of them


def test_a_claim_about_what_the_table_does_not_have_is_a_problem() -> None:
    assert "no event gone" in _problems(event="gone")[0]
    assert "does not read" in _problems(event="pause", when={"op": "tool"})[0]
    assert "computes no fact" in _problems(fact="gone", cases=[])[0]


def test_a_fact_claim_checks_each_case_against_the_function_the_table_names() -> None:
    from mas.runtime.kernel import facts

    case = {"blacklist": ["a"], "scheduled": "TOOL_CALL", "tool": "a"}
    assert _problems(fact="listed", cases=[{**case, "is": True}]) == []
    assert "listed" in _problems(fact="listed", cases=[{**case, "is": False}])[0]
    assert facts.listed(("a",), "TOOL_CALL", "b") is False and facts.listed(("a",), "LLM_CALL", "a") is False
