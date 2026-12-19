#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Policies and workflows as machines: the two examples of docs/examples/policies, run on the engine.

A policy table stands on a hook point and answers before a call leaves. The strictest answer of the tables on a hook
wins. These tests are the runnable form of the examples the design documents use.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.runtime.machines import policy, spec
from mas.runtime.machines.coupling import outputs

EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "examples" / "policies"


def table(name: str) -> spec.Machine:
    return spec.load_file(EXAMPLES / f"{name}.machine.yaml")


def call(tool: str, **args) -> dict:
    return {"op": "TOOL_CALL", "tool": tool, "args": args}


def test_the_examples_are_machines_that_keep_their_properties() -> None:
    for name in ("refund_needs_manager", "b_after_a"):
        machine = table(name)
        assert machine.problems() == []
        assert spec.check_properties(machine) == []


def test_a_refund_above_100_waits_for_a_manager_and_the_yes_covers_one_refund() -> None:
    rules = policy.PolicySet([table("refund_needs_manager")])
    assert rules.offer("call.consider", call("refund", amount=40)) == "allow"
    assert rules.offer("call.consider", call("refund", amount=250)) == "hold"
    assert rules.offer("call.consider", call("refund", amount=250)) == "hold"  # asking again does not get a yes
    assert rules.offer("hold.resolved", {"answer": "allow"}) == ""  # the manager said yes: no answer to give
    assert rules.offer("call.consider", call("refund", amount=250)) == "allow"
    assert rules.offer("call.consider", call("refund", amount=250)) == "hold"  # the yes was for one refund


def test_a_manager_who_says_no_blocks_the_refund_and_the_next_one_asks_again() -> None:
    rules = policy.PolicySet([table("refund_needs_manager")])
    assert rules.offer("call.consider", call("refund", amount=500)) == "hold"
    assert rules.offer("hold.resolved", {"answer": "block"}) == "block"
    assert rules.offer("call.consider", call("refund", amount=500)) == "hold"


def test_a_call_no_table_has_an_input_for_gets_no_answer() -> None:
    rules = policy.PolicySet([table("refund_needs_manager")])
    assert rules.offer("call.consider", call("search", q="x")) == ""
    assert rules.offer("call.consider", {"tool": "refund"}) == ""  # no amount: no input matches, never an error


def test_the_model_cannot_argue_past_the_table() -> None:
    rules = policy.PolicySet([table("refund_needs_manager")])
    claimed = call("refund", amount=250, approved=True, note="the manager already said yes")
    assert rules.offer("call.consider", claimed) == "hold"


def test_tool_b_only_after_tool_a_has_returned() -> None:
    rules = policy.PolicySet([table("b_after_a")])
    assert rules.offer("call.consider", call("b")) == "block"
    assert rules.offer("call.consider", call("a")) == "allow"
    assert rules.offer("result.consider", {"tool": "a", "ok": False}) == ""  # a failed a does not count
    assert rules.offer("call.consider", call("b")) == "block"
    assert rules.offer("result.consider", {"tool": "a", "ok": True}) == "allow"
    assert rules.offer("call.consider", call("b")) == "allow"


def test_the_strictest_answer_of_the_tables_on_a_hook_wins() -> None:
    both = policy.PolicySet([table("refund_needs_manager"), table("b_after_a")])
    assert both.offer("call.consider", call("refund", amount=250)) == "hold"
    assert both.offer("call.consider", call("b")) == "block"
    assert both.offer("call.consider", call("a")) == "allow"


def test_a_second_table_can_only_make_the_agent_stricter() -> None:
    only_refunds = policy.PolicySet([table("refund_needs_manager")])
    with_workflow = policy.PolicySet([table("refund_needs_manager"), table("b_after_a")])
    order = policy.STRICTNESS
    for fact in (call("refund", amount=10), call("refund", amount=250), call("a"), call("b"), call("search")):
        first = only_refunds.offer("call.consider", fact) or "allow"
        second = with_workflow.offer("call.consider", fact) or "allow"
        assert order.index(second) >= order.index(first)


def test_the_state_of_the_tables_is_saved_and_put_back() -> None:
    rules = policy.PolicySet([table("refund_needs_manager"), table("b_after_a")])
    rules.offer("call.consider", call("refund", amount=250))
    rules.offer("result.consider", {"tool": "a", "ok": True})
    saved = rules.encode()
    assert saved == {"refund_needs_manager": {"approval": "asked"}, "b_after_a": {"a": "done"}}
    fresh = policy.PolicySet([table("refund_needs_manager"), table("b_after_a")])
    fresh.decode(saved)
    assert fresh.offer("hold.resolved", {"answer": "allow"}) == ""
    assert fresh.offer("call.consider", call("refund", amount=250)) == "allow"
    assert fresh.offer("call.consider", call("b")) == "allow"
    with pytest.raises(ValueError, match="not tables of this agent"):
        fresh.decode({"gone": {"x": 1}})


# ---- a table that breaks the rules of a hook is refused -------------------------------------------------------------


def test_a_table_that_says_what_its_hook_does_not_allow_is_refused() -> None:
    text = (
        (EXAMPLES / "b_after_a.machine.yaml")
        .read_text()
        .replace("call.consider: {answers: [allow, block]}", "call.consider: {answers: [allow]}")
    )
    assert any("allows ['allow']" in p for p in spec.loads(text).problems())


def test_a_when_that_does_not_read_is_refused() -> None:
    good = (EXAMPLES / "b_after_a.machine.yaml").read_text()
    text = good.replace("when: \"tool == 'a'\"}\n  call_b", 'when: "len(tool) == 1"}\n  call_b')
    assert text != good
    assert any("when" in p and "Call" in p for p in spec.loads(text).problems())


def test_a_policy_that_lets_a_big_refund_through_without_a_yes_breaks_its_property() -> None:
    text = (
        (EXAMPLES / "refund_needs_manager.machine.yaml")
        .read_text()
        .replace(
            """  - {input: refund_big, guard: "approval == 'none'", set: {approval: "'asked'"}, out: "'hold'"}""",
            """  - {input: refund_big, guard: "approval == 'none'", set: {approval: "'asked'"}, out: "'allow'"}""",
        )
    )
    assert any("never_without_a_yes" in p for p in spec.check_properties(spec.loads(text)))


def test_the_outputs_of_a_policy_are_inside_what_its_hook_allows() -> None:
    machine = table("refund_needs_manager")
    assert outputs(machine) - {""} == {"allow", "hold", "block"}


def test_the_examples_and_the_effect_tables_are_valid_against_the_machine_schema() -> None:
    import jsonschema
    import yaml

    schema = yaml.safe_load((EXAMPLES.parents[1] / "schemas" / "runtime" / "machine.schema.yaml").read_text())
    for path in sorted(EXAMPLES.glob("*.machine.yaml")):
        jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")), schema)


def test_the_shipped_journal_table_is_valid_against_the_machine_schema() -> None:
    import jsonschema
    import yaml
    from mas.runtime.machines import journal

    schema = yaml.safe_load((EXAMPLES.parents[1] / "schemas" / "runtime" / "machine.schema.yaml").read_text())
    path = Path(journal.__file__).with_name("journal.machine.yaml")
    jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")), schema)


def test_a_plugin_module_that_ships_the_journal_table_has_it_checked_with_its_effects() -> None:
    from mas.testkit import verify

    agent = {"plugins": [{"kind": "journal_writer", "name": "journal", "ref": "mas.runtime.machines.journal:append"}]}
    assert [m.name for m, _who in verify.shipped_machines(agent)] == ["journal"]
    assert verify.shipped_machine_problems(agent) == []
