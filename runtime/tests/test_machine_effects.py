#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Effects: a rule names shared Python by name, its answer is fed back to the table as an input, in the same step."""

from __future__ import annotations

import pytest
from mas.runtime.machines import effects, spec

GATE = """schema: machine/v1
name: gate
needs: []
effects:
  gov: {effect: governance.check, answers: [allow, hold, block]}
  note: {effect: ledger.note}
vars:
  phase: {domain: [idle, asking, sent, held], init: idle}
observe: [phase]
inputs:
  call: {}
  allowed: {from: gov, answer: allow, where: "phase == 'asking'"}
  held: {from: gov, answer: hold, where: "phase == 'asking'"}
  blocked: {from: gov, answer: block, where: "phase == 'asking'"}
rules:
  - {input: call, guard: "phase == 'idle'", set: {phase: "'asking'"}, out: "'ask'", do: [gov]}
  - {input: call, guard: "phase != 'idle'", out: "'refuse'", accepted: false}
  - {input: allowed, set: {phase: "'sent'"}, out: "'send'", do: [note]}
  - {input: held, set: {phase: "'held'"}, out: "'ask_human'"}
  - {input: blocked, set: {phase: "'idle'"}, out: "'error'"}
"""


def registry(answer: str | None = "allow") -> dict[str, effects.Effect]:
    seen: list[str] = []
    reg: dict[str, effects.Effect] = {}

    def add(name: str, answers: tuple[str, ...], fn) -> None:
        reg[name] = effects.Effect(name, f"{name}/v1", answers, fn)

    add("governance.check", ("allow", "hold", "block"), lambda ctx: answer)
    add("ledger.note", (), lambda ctx: seen.append("noted"))
    reg["seen"] = seen  # type: ignore[assignment]
    return reg


def build(answer: str | None = "allow"):
    reg = registry(answer)
    seen = reg.pop("seen")  # type: ignore[assignment]
    return effects.Interpreter(spec.loads(GATE).check(), reg), seen


@pytest.mark.parametrize(
    ("answer", "phase", "outs"),
    [
        ("allow", "sent", ["ask", "send"]),
        ("hold", "held", ["ask", "ask_human"]),
        ("block", "idle", ["ask", "error"]),
    ],
)
def test_the_answer_of_an_effect_is_the_next_input_of_the_table(answer: str, phase: str, outs: list[str]) -> None:
    run, _seen = build(answer)
    state, said, ran = run.step(run.machine.initial(), "call")
    assert run.machine.env(state)["phase"] == phase
    assert said == outs
    assert ran[0] == ("governance.check", answer)


def test_a_rule_runs_its_effects_after_it_and_an_effect_without_answers_feeds_nothing_back() -> None:
    run, seen = build("allow")
    _state, _said, ran = run.step(run.machine.initial(), "call")
    assert ran == [("governance.check", "allow"), ("ledger.note", "")]
    assert seen == ["noted"]


def test_an_effect_that_answers_outside_its_set_is_a_bug_not_a_move() -> None:
    run, _ = build("maybe")
    with pytest.raises(effects.EffectAnswerError, match="answered 'maybe'"):
        run.step(run.machine.initial(), "call")
    run, _ = build(None)
    with pytest.raises(effects.EffectAnswerError, match="gave no answer"):
        run.step(run.machine.initial(), "call")


def test_a_table_that_calls_an_effect_nobody_registered_is_refused() -> None:
    with pytest.raises(ValueError, match="not registered"):
        effects.Interpreter(spec.loads(GATE).check(), {})


def test_a_table_with_no_input_for_an_answer_of_its_effect_is_refused() -> None:
    reg = registry()
    reg.pop("seen")
    reg["governance.check"] = effects.Effect(
        "governance.check", "g/v1", ("allow", "hold", "block", "end"), lambda c: "allow"
    )
    with pytest.raises(ValueError, match="may answer 'end'"):
        effects.Interpreter(spec.loads(GATE).check(), reg)


def test_a_table_that_names_an_effect_or_an_answer_it_does_not_have_is_refused() -> None:
    assert any("not an effect" in p for p in spec.loads(GATE.replace("do: [gov]", "do: [nope]")).problems())
    assert any("never answers" in p for p in spec.loads(GATE.replace("answer: block", "answer: end")).problems())


def test_effects_that_keep_asking_for_each_other_stop() -> None:
    sends = "{input: allowed, set: {phase: \"'sent'\"}, out: \"'send'\", do: [note]}"
    loops = "{input: allowed, set: {phase: \"'asking'\"}, out: \"'again'\", do: [gov]}"
    again = GATE.replace(sends, loops)
    assert again != GATE
    reg = registry("allow")
    reg.pop("seen")
    run = effects.Interpreter(spec.loads(again).check(), reg)
    with pytest.raises(effects.EffectAnswerError, match="feed each other"):
        run.step(run.machine.initial(), "call")


def test_registering_an_effect_twice_is_refused() -> None:
    effects.REGISTRY.pop("test.twice", None)
    effects.effect("test.twice", contract="t/v1")(lambda ctx: None)
    try:
        with pytest.raises(ValueError, match="twice"):
            effects.effect("test.twice", contract="t/v1")(lambda ctx: None)
    finally:
        effects.REGISTRY.pop("test.twice", None)


def test_the_steps_of_an_interpreter_are_observed_like_any_step() -> None:
    from mas.runtime.machines import trace

    run, _ = build("hold")
    got: list[dict] = []
    old = trace.set_trace(True, sink=got.append)
    try:
        run.step(run.machine.initial(), "call")
    finally:
        trace.set_trace(old)
    assert [(e["input"], e["out"]) for e in got] == [("call", "ask"), ("held", "ask_human")]
