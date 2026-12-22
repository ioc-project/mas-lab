#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The queue driver: tables and stores step on messages, executors answer commands, outer commands leave."""

from __future__ import annotations

import pytest
from mas.runtime.machines import effects, runner, spec

TABLE = """schema: machine/v1
name: gate
effects:
  gov: {effect: t.judge, answers: [allow, block]}
  send: {effect: t.send}
vars:
  phase: {domain: [idle, asking, sent], init: idle}
observe: [phase]
inputs:
  call: {}
  allowed: {from: gov, answer: allow}
  blocked: {from: gov, answer: block}
rules:
  - {input: call, guard: "phase == 'idle'", set: {phase: "'asking'"}, out: "'ask'", do: [gov]}
  - {input: call, guard: "phase != 'idle'", out: "'refuse'", accepted: false}
  - {input: allowed, set: {phase: "'sent'"}, out: "'send'", do: [send]}
  - {input: blocked, set: {phase: "'idle'"}, out: "'error'"}
"""


def registry(answer: str = "allow") -> dict[str, effects.Effect]:
    return {
        "t.judge": effects.Effect("t.judge", "t/v1", ("allow", "block"), lambda ctx: ctx["verdict"]),
        "t.send": effects.Effect("t.send", "t/v1", (), lambda ctx: None, outer=True),
    }


def test_an_outer_command_leaves_through_the_outbox_and_is_not_run() -> None:
    machine = spec.loads(TABLE).check()
    run = runner.Runner({"gate": machine}, registry())
    states = {"gate": machine.initial()}
    res = run.run(states, runner.Msg("gate", "call"), {"verdict": "allow"})
    assert res.outs == [("gate", "ask"), ("gate", "send")]
    assert res.outbox == [("t.send", {"verdict": "allow"})]
    assert machine.env(states["gate"])["phase"] == "sent"
    assert ("t.send", "") in res.ran


def test_a_blocked_call_sends_nothing() -> None:
    machine = spec.loads(TABLE).check()
    run = runner.Runner({"gate": machine}, registry())
    states = {"gate": machine.initial()}
    res = run.run(states, runner.Msg("gate", "call"), {"verdict": "block"})
    assert res.outbox == []
    assert machine.env(states["gate"])["phase"] == "idle"


def test_a_store_steps_on_the_payload_and_may_put_messages_on_the_inbox() -> None:
    machine = spec.loads(TABLE).check()

    def ledger(state, msg):
        rows = (*(state or ()), msg.payload)
        return rows, ([runner.Msg("gate", "call")] if msg.symbol == "append" else [])

    run = runner.Runner({"gate": machine}, registry(), {"ledger": ledger})
    states = {"gate": machine.initial()}
    res = run.run(states, runner.Msg("ledger", "append", "row-1"), {"verdict": "allow"})
    assert states["ledger"] == ("row-1",)
    assert [out for _m, out in res.outs] == ["ask", "send"]


def test_two_machines_share_one_inbox_and_each_answer_goes_back_to_its_own_table() -> None:
    one, two = spec.loads(TABLE).check(), spec.loads(TABLE.replace("name: gate", "name: gate2")).check()
    run = runner.Runner({"gate": one, "gate2": two}, registry())
    states = {"gate": one.initial(), "gate2": two.initial()}
    run.run(states, runner.Msg("gate2", "call"), {"verdict": "allow"})
    assert one.env(states["gate"])["phase"] == "idle"
    assert two.env(states["gate2"])["phase"] == "sent"


def test_stores_that_feed_each_other_stop() -> None:
    machine = spec.loads(TABLE).check()

    def ping(state, msg):
        return state, [runner.Msg("pong", "x")]

    def pong(state, msg):
        return state, [runner.Msg("ping", "x")]

    run = runner.Runner({"gate": machine}, registry(), {"ping": ping, "pong": pong})
    with pytest.raises(effects.EffectAnswerError, match="feed each other"):
        run.run({"gate": machine.initial()}, runner.Msg("ping", "x"))


def test_a_table_with_an_unregistered_effect_is_refused_at_build() -> None:
    with pytest.raises(ValueError, match="not registered"):
        runner.Runner({"gate": spec.loads(TABLE).check()}, {})


def test_the_interpreter_is_the_runner_with_one_machine() -> None:
    machine = spec.loads(TABLE).check()
    state, outs, ran = runner.Interpreter(machine, registry()).step(machine.initial(), "call", {"verdict": "allow"})
    assert outs == ["ask", "send"]
    assert [name for name, _ in ran] == ["t.judge", "t.send"]
    assert machine.env(state)["phase"] == "sent"
