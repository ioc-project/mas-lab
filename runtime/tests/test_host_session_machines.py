#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host and session tables: well formed, their claims hold, and each agrees with the code they replaced."""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest
from mas.runtime.driver.executors import ctx_calls
from mas.runtime.driver.tables import Driven
from mas.runtime.machines import spec
from mas.runtime.session.rules import delta_verdict, status_step, steer_route

NAMES = (
    "host_life",
    "host_admit",
    "forward_hops",
    "session_status",
    "spec_delta",
    "steer_route",
    "turn_send",
    "turn_outcome",
    "turn_close",
    "resend",
    "host_serve",
    "turn_guard",
)
B = (False, True)


@pytest.mark.parametrize("name", NAMES)
def test_the_table_is_well_formed_and_its_claims_hold(name: str) -> None:
    machine = spec.load(name)
    walk = machine.bounded() if machine.params else machine
    assert machine.problems() == []
    assert spec.check_properties(walk) == []
    assert machine.dead_rules() == []
    assert machine.properties, "a table states claims of its own"


def _admit(event, life, busy, steerable, caller, full=False):
    from mas.library.standard.lib.comm.host_rules import decide

    return decide(event, life=life, busy=busy, steerable=steerable, caller=caller, full=full)


@pytest.mark.parametrize(
    ("life", "busy", "steerable", "caller"), list(itertools.product(("running", "paused", "aborted"), B, B, B))
)
def test_host_admit_agrees_with_the_old_decision_code(life, busy, steerable, caller) -> None:
    for action in ("start", "steer", "queue", "drop", "decline", "forward"):
        want = action
        if want == "steer" and not (busy and steerable):
            want = "start"
        if life == "paused" and want in {"start", "steer"}:
            want = "decline_paused" if caller else "queue"
        if life == "aborted":  # the old code let a racing abort through; the table holds the message back
            continue
        assert _admit(action, life, busy, steerable, caller) == want
    idle_running = life == "running" and not busy
    assert _admit("fallback", life, busy, steerable, caller) == ("start" if idle_running else "queue")
    assert _admit("take", life, busy, steerable, caller) == ("go" if idle_running else "skip")
    assert _admit("recheck", life, busy, steerable, caller) == ("go" if life == "running" else "skip")


@pytest.mark.parametrize("policy", ("reject", "drop_newest", "drop_oldest"))
def test_overflow_policy(policy) -> None:
    assert _admit(f"overflow_{policy}", "running", False, False, False, full=False) == "room"
    assert _admit(f"overflow_{policy}", "running", False, False, False, full=True) == policy


def test_host_life_and_hops() -> None:
    from mas.library.standard.lib.comm.host_rules import forwards, life_step

    assert life_step("running", "pause") == ("paused", "paused")
    assert life_step("aborted", "pause") == ("aborted", "unchanged")
    assert life_step("paused", "resume") == ("running", "resumed")
    assert life_step("running", "resume")[1] == "refused"
    assert life_step("paused", "abort") == ("aborted", "aborted")
    assert life_step("aborted", "put")[1] == "refuse" and life_step("paused", "put")[1] == "admit"
    assert [forwards(h, 8) for h in (0, 7, 8, 9)] == [True, True, False, False]


@pytest.mark.parametrize(("paused", "peer", "llm", "turn"), list(itertools.product(B, B, B, B)))
def test_steer_route_agrees_with_the_old_branches(paused, peer, llm, turn) -> None:
    def old(when: str) -> str:
        if when == "after":
            return "queue_after"
        if paused:
            return "deny_paused"
        if peer and not (llm or turn):
            return "queue_idle"
        if when == "replace":
            return "replace_llm" if llm else "queue_no_llm" if turn else "run_replace"
        return "preempt_llm" if llm else "queue_no_llm" if turn else "inject"

    for when in ("after", "preempt", "replace"):
        assert steer_route(when, paused=paused, peer=peer, llm=llm, turn=turn) == old(when)


@pytest.mark.parametrize(("closed", "invalid", "stale"), list(itertools.product(B, B, B)))
def test_spec_delta_agrees_with_the_old_verdict(closed, invalid, stale) -> None:
    want = "busy" if closed else "reject" if invalid else "conflict" if stale else "apply"
    assert delta_verdict(closed=closed, invalid=invalid, stale=stale) == want


@pytest.mark.parametrize("status", ("created", "active", "paused", "checkpointing", "terminated"))
def test_session_status_agrees_with_the_old_pause_and_resume(status) -> None:
    assert status_step(status, "pause") == ("paused", "paused")
    after, out = status_step(status, "resume")
    assert (out == "refused") == (status == "terminated")
    assert after == ("terminated" if status == "terminated" else "active")
    assert status_step(status, "stopped")[1] == ("stopped" if status == "paused" else "deny")
    assert status_step(status, "stopped_auto") == (("paused", "stopped") if status == "paused" else ("paused", "pause"))


def test_each_decision_is_an_observed_step() -> None:
    seen: list[tuple[str, str]] = []
    old = spec.set_observer(lambda m, inp, *_: seen.append((m.name, inp)))
    try:
        steer_route("after", paused=False, peer=False, llm=False, turn=False)
    finally:
        spec.set_observer(old)
    assert seen == [("steer_route", "after")]


def test_a_message_racing_an_abort_is_held_back_not_started() -> None:
    """Behaviour change, on purpose: the old code only looked at ``paused``, so a message that reached the decision
    after an abort landed (the host re-reads the life under its lock) could still start a turn. An aborted session is
    treated like a paused one there: a call is declined, any other message queued (the abort refuses the queue)."""
    assert _admit("start", "aborted", False, False, False) == "queue"
    assert _admit("start", "aborted", False, False, True) == "decline_paused"
    assert _admit("steer", "aborted", True, True, False) == "queue"
    assert _admit("take", "aborted", False, False, False) == "skip"
    assert _admit("fallback", "aborted", False, False, False) == "queue"


@pytest.mark.parametrize(("ends", "delegated", "ended", "again"), list(itertools.product(B, B, B, B)))
def test_turn_send_agrees_with_check_end(ends, delegated, ended, again) -> None:
    from mas.library.standard.lib.comm.host_rules import send_verdict

    if ends and delegated:
        want = "refuse_delegated"
    elif not ended:
        want = "ok"
    else:
        want = "repeat" if ends and again else "refuse_ended"
    assert send_verdict(ends=ends, delegated=delegated, ended=ended, again=again) == want


@pytest.mark.parametrize(("failure", "sent", "delegated", "user"), list(itertools.product(B, B, B, B)))
def test_turn_outcome_agrees_with_the_old_chain(failure, sent, delegated, user) -> None:
    from mas.library.standard.lib.comm.host_rules import turn_outcome

    stands = failure and not sent
    want = "error" if stands else "reply" if delegated or user else "send" if sent else "no_send"
    assert turn_outcome(failure=failure, sent=sent, delegated=delegated, user=user) == (stands, want)


@pytest.mark.parametrize(
    ("settled", "outcome", "delegated", "after_error", "failure"),
    list(itertools.product(B, ("reply", "send", "no_send", "error"), B, B, B)),
)
def test_turn_close_agrees_with_end_turn(settled, outcome, delegated, after_error, failure) -> None:
    from mas.library.standard.lib.comm.host_rules import close_turn

    if settled:
        want = "skip"
    elif outcome not in ("reply", "send") and not delegated and not (failure and after_error):
        want = "make"
    else:
        want = "nocall"
    assert (
        close_turn(settled=settled, outcome=outcome, delegated=delegated, after_error=after_error, failure=failure)
        == want
    )


@pytest.mark.parametrize(("made", "answered", "has_call", "failure"), list(itertools.product(B, B, B, B)))
def test_route_call_agrees_with_end_turn(made, answered, has_call, failure) -> None:
    from mas.library.standard.lib.comm.host_rules import route_call

    if answered and not made:
        pytest.skip("answered is only asked of a call that was made")
    kept = made and not answered
    want = "call" if kept and has_call else ("raise" if failure else "done")
    if made and answered:
        want = "answered_raise" if failure else "answered"
    assert route_call(made=made, answered=answered, has_call=has_call, failure=failure) == want


def test_resend_and_waiting() -> None:
    from mas.library.standard.lib.comm.host_rules import decide, first_run

    assert first_run(False) and not first_run(True)
    assert decide("waiting", wakes=True) == "wake" and decide("waiting", wakes=False) == "serve_here"


def test_session_terminate_and_pause_events() -> None:
    assert status_step("active", "terminate") == ("terminated", "terminated")
    assert status_step("active", "pause") == ("paused", "paused")


# ---- host_serve: the loop of an inbox host, as the table drives it ---------------------------------------------------


class _Host:
    """What the host says, word by word, for each command the table gives (E-HOST); the commands are recorded."""

    def __init__(self, script: dict[str, list[str]]) -> None:
        self.script = {verb: list(words) for verb, words in script.items()}
        self.calls: list[str] = []

    def __getattr__(self, verb: str):
        def say() -> str | None:
            self.calls.append(verb)
            words = self.script.get(verb)
            return words.pop(0) if words else None

        return say


_SERVED = (
    (
        "serve",
        {"take": ["taken", "nothing"], "render": ["rendered"], "run": ["ran"], "release": ["released"]},
        ["take", "taken", "run", "served", "more", "idle"],
        ["take", "render", "run", "deliver", "release", "take"],
    ),
    (
        "serve",
        {"take": ["taken", "nothing"], "render": ["render_failed"], "release": ["released"]},
        ["take", "taken", "refused", "more", "idle"],
        ["take", "render", "refuse", "release", "take"],
    ),
    (
        "serve",
        {
            "take": ["taken", "taken", "nothing"],
            "render": ["rendered"] * 2,
            "run": ["run_failed", "ran"],
            "release": ["released"] * 2,
        },
        ["take", "taken", "run", "refused", "more", "taken", "run", "served", "more", "idle"],
        ["take", "render", "run", "refuse", "release", "take", "render", "run", "deliver", "release", "take"],
    ),
    ("settled", {"ends": ["drain"]}, ["settle", "drain"], ["ends"]),
    ("settled", {"ends": ["batch"], "wakes": ["wake"]}, ["settle", "batch", "woke"], ["ends", "wakes", "wake"]),
    (
        "settled",
        {
            "ends": ["batch", "drain"],
            "wakes": ["here"],
            "take": ["taken"],
            "render": ["rendered"],
            "run": ["ran"],
            "release": ["released"],
        },
        ["settle", "batch", "take", "taken", "run", "served", "more", "drain"],
        ["ends", "wakes", "take", "render", "run", "deliver", "release", "ends"],
    ),
)


def _served(table, entry, script):
    host = _Host(script)
    try:
        state, outs, accepted = Driven(table, ctx_calls.HOST_TABLE).run(table.initial(), entry, host, steps=None)
    except (spec.Refusal, ValueError, IndexError):
        return None
    return outs, host.calls, accepted and state[:2] == table.initial()[:2]  # and the loop ends at rest, holding nothing


@pytest.mark.parametrize(("entry", "script", "outs", "calls"), _SERVED)
def test_host_serve_takes_runs_and_settles_each_batch_as_the_old_loop_did(entry, script, outs, calls) -> None:
    assert _served(spec.load("host_serve"), entry, script) == (outs, calls, True)


def _serve_mutants():
    """Every rule of host_serve, changed three ways: its output, its update, its guard."""
    for i, r in enumerate(spec.load("host_serve").rules):
        yield f"rule {i} ({r.input}) says another output", i, replace(r, out="'zzz'")
        if r.set:
            yield f"rule {i} ({r.input}) forgets its update", i, replace(r, set={})
        if r.guard != "True":
            yield f"rule {i} ({r.input}) never applies", i, replace(r, guard="False")


@pytest.mark.parametrize("label,index,rule", list(_serve_mutants()), ids=lambda x: x if isinstance(x, str) else "")
def test_every_rule_of_host_serve_has_a_mutant_the_scenarios_catch(label, index, rule) -> None:
    m = spec.load("host_serve")
    mutant = replace(m, rules=tuple(rule if j == index else r for j, r in enumerate(m.rules)))
    stray = rule.accepted is False  # a stray answer is refused whatever it says: no scenario feeds one
    caught = stray or any(_served(mutant, e, s) != (o, c, True) for e, s, o, c in _SERVED)
    assert caught, f"{label}: no scenario notices"
