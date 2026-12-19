#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Hosting the tables of an importer: documents read whole, tables checked, cases, the numbers of a call, the answer."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest
from mas.library.standard.plugins.policy_import import hosting
from mas.library.standard.plugins.policy_import.hosting import ImportedGovernance, ImportedPolicies

TABLE: dict[str, Any] = {
    "schema": "machine/v1",
    "name": "tiny",
    "links": [{"from": "dp_scheduler.call", "to": "tiny.x", "role": "veto", "answers": ["block"]}],
    "vars": {"v": {"domain": ["a"], "init": "a"}},
    "observe": ["v"],
    "inputs": {"x": {"when": "tool == 'x'"}},
    "rules": [{"input": "x", "out": "'block'"}],
}


class Tiny:
    FORMAT: ClassVar[str] = "tiny"
    EXAMPLES: ClassVar[list] = []
    UNSUPPORTED: ClassVar[list] = []

    def __init__(self, table: dict[str, Any] | None = None) -> None:
        self.table = table or TABLE

    def compile(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        return [self.table]


def test_a_document_is_a_yaml_or_json_mapping(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text("permission: [1]\n", encoding="utf-8")
    (tmp_path / "b.jsonld").write_text('{"@type": "Set"}', encoding="utf-8")
    assert hosting.read_document(tmp_path / "a.yaml") == {"permission": [1]}
    assert hosting.read_document(tmp_path / "b.jsonld") == {"@type": "Set"}


def test_a_document_that_is_not_a_mapping_or_is_too_big_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "list.yaml").write_text("- 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="is a mapping"):
        hosting.read_document(tmp_path / "list.yaml")
    monkeypatch.setattr(hosting, "MAX_DOCUMENT_BYTES", 3)
    with pytest.raises(ValueError, match="at most 3 bytes"):
        hosting.read_document(tmp_path / "list.yaml")


def test_the_tables_of_an_importer_are_machines_the_policy_set_takes() -> None:
    (table,) = hosting.tables_of(Tiny(), {})
    assert table.machine.name == "tiny"
    assert ImportedPolicies([table]).offer("dp_scheduler.call", {"tool": "x", "args": {}}) == "block"


def test_a_table_that_breaks_a_rule_of_the_spec_is_refused_like_a_hand_written_one() -> None:
    broken = {**TABLE, "rules": []}  # no rule for the input: not total
    with pytest.raises(ValueError, match="exactly one rule"):
        hosting.tables_of(Tiny(broken), {})
    with pytest.raises(ValueError, match="unknown keys"):
        hosting.tables_of(Tiny({**TABLE, "hooks": []}), {})


# ---- documents in XML ----------------------------------------------------------------------------------------------


def test_an_xml_document_is_handed_whole_to_the_importer(tmp_path: Path) -> None:
    (tmp_path / "w.bpmn").write_text('\n  <?xml version="1.0"?><definitions/>', encoding="utf-8")
    assert hosting.read_document(tmp_path / "w.bpmn") == {"xml": '\n  <?xml version="1.0"?><definitions/>'}


# ---- what a table may read of a call: its digest, a number argument, a case ----------------------------------------

CALL = "dp_scheduler.call"


def _digest_table() -> dict[str, Any]:
    """Asks the host for the call's digest; a call is let through once, and only the one it was first asked for."""
    return {
        "schema": "machine/v1",
        "name": "digest",
        "params": ["digest", "args_n"],
        "links": [{"from": CALL, "to": "digest.c", "role": "veto", "answers": ["allow", "block"]}],
        "vars": {"held": {"domain": "nat", "init": 0}, "total": {"domain": "nat", "init": 0}},
        "observe": ["held", "total"],
        "inputs": {"c": {"when": "tool == 't'", "where": "total <= bound"}},
        "rules": [
            {"input": "c", "guard": "held == 0", "set": {"held": "digest", "total": "args_n"}, "out": "'allow'"},
            {"input": "c", "guard": "held == digest", "out": "'allow'"},
            {"input": "c", "guard": "held != 0 and held != digest", "out": "'block'"},
        ],
    }


def test_a_table_reads_the_digest_of_the_call_and_a_number_argument_of_it() -> None:
    (table,) = hosting.tables_of(Tiny(_digest_table()), {})
    rules = ImportedPolicies([table])
    assert rules.offer(CALL, {"tool": "t", "args": {"n": 3, "x": 1}}) == "allow"
    assert rules.offer(CALL, {"tool": "t", "args": {"x": 1, "n": 3}}) == "allow"  # the order of keys is no matter
    assert rules.offer(CALL, {"tool": "t", "args": {"n": 3, "x": 2}}) == "block"
    assert rules.offer(CALL, {"tool": "u", "args": {}}) == ""
    assert hosting.call_digest({"tool": "t", "args": {}}) != hosting.call_digest({"tool": "u", "args": {}})
    assert hosting.call_digest({}) > 0


@pytest.mark.parametrize(
    ("value", "counted"),
    [
        (5, 5),
        (0.2, 1),
        (2.0, 2),
        (-1, hosting.HUGE),
        (float("inf"), hosting.HUGE),
        (float("nan"), hosting.HUGE),
        ("5", hosting.HUGE),
        (True, hosting.HUGE),
        (None, hosting.HUGE),
        (10**20, hosting.HUGE),
    ],
)
def test_a_number_that_is_not_a_whole_number_is_counted_so_that_a_limit_refuses_what_follows(
    value: Any, counted: int
) -> None:
    assert hosting._amount(value) == counted


def test_a_table_that_asks_for_no_params_gets_none_and_a_call_without_arguments_still_has_a_digest() -> None:
    rules = ImportedPolicies(hosting.tables_of(Tiny(_digest_table()), {}))
    assert rules.offer(CALL, {"tool": "t", "args": "not a mapping"}) == "allow"
    (plain,) = hosting.tables_of(Tiny(), {})
    assert ImportedPolicies([plain]).offer(CALL, {"tool": "x", "args": {}}) == "block"


def _case_table() -> dict[str, Any]:
    return {
        "schema": "machine/v1",
        "name": "cased",
        "case": "order",
        "links": [{"from": CALL, "to": "cased.c", "role": "veto", "answers": ["allow", "block"]}],
        "vars": {"n": {"domain": ["a", "b"], "init": "a"}},
        "observe": ["n"],
        "inputs": {"c": {"when": "tool == 't'"}},
        "rules": [
            {"input": "c", "guard": "n == 'a'", "set": {"n": "'b'"}, "out": "'allow'"},
            {"input": "c", "guard": "n == 'b'", "out": "'block'"},
        ],
    }


def test_a_table_with_a_case_keeps_one_state_for_each_case() -> None:
    (table,) = hosting.tables_of(Tiny(_case_table()), {})
    rules = ImportedPolicies([table])
    assert rules.offer(CALL, {"tool": "t", "args": {"order": "o1"}}) == "allow"
    assert rules.offer(CALL, {"tool": "t", "args": {"order": "o1"}}) == "block"
    assert rules.offer(CALL, {"tool": "t", "args": {"order": 7}}) == "allow"  # a number names a case too
    assert rules.offer(CALL, {"tool": "t", "args": {"order": "o2"}}) == "allow"
    saved = rules.encode()
    assert set(saved) == {"cased@o1", "cased@7", "cased@o2"}  # one table of the set for each case, by a stable name
    again = ImportedPolicies([table])
    again.decode(saved)
    assert again.offer(CALL, {"tool": "t", "args": {"order": "o1"}}) == "block"
    assert again.offer(CALL, {"tool": "t", "args": {"order": "o3"}}) == "allow"
    again.decode({})  # a case the checkpoint has no state for starts again
    assert again.offer(CALL, {"tool": "t", "args": {"order": "o1"}}) == "allow"


@pytest.mark.parametrize(
    "args", [{}, {"order": ""}, {"order": True}, {"order": None}, {"order": "x" * 201}, {"order": [1]}]
)
def test_a_call_that_names_no_usable_case_is_blocked_not_let_through(args: dict[str, Any]) -> None:
    (table,) = hosting.tables_of(Tiny(_case_table()), {})
    rules = ImportedPolicies([table])
    assert rules.offer(CALL, {"tool": "t", "args": args}) == "block"
    assert rules.offer("dp_scheduler.result", {"tool": "t", "args": args, "ok": True}) == ""
    assert rules.states == {} and rules.encode() == {}


def test_a_table_does_not_follow_more_cases_than_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosting, "MAX_CASES", 2)
    (table,) = hosting.tables_of(Tiny(_case_table()), {})
    rules = ImportedPolicies([table])
    assert [rules.offer(CALL, {"tool": "t", "args": {"order": o}}) for o in ("a", "b", "c")] == [
        "allow",
        "allow",
        "block",
    ]
    assert rules.offer(CALL, {"tool": "t", "args": {"order": "a"}}) == "block"  # a known case is still followed


def test_a_table_with_effects_and_a_case_runs_per_case() -> None:
    table = {**_case_table(), "effects": []}
    (machine,) = hosting.tables_of(Tiny(table), {})
    rules = ImportedPolicies([machine])
    assert rules.offer(CALL, {"tool": "t", "args": {"order": "o1"}}) == "allow"


def test_the_case_of_a_table_is_the_name_of_an_argument() -> None:
    hosting.tables_of(Tiny({**_case_table(), "case": "order_id"}), {})
    for bad in ("not a name", "1x"):
        with pytest.raises(ValueError, match="case"):
            hosting.tables_of(Tiny({**_case_table(), "case": bad}), {})


# ---- the human's answer as the governance plugin offers it ---------------------------------------------------------


def _asking() -> ImportedPolicies:
    """Holds a call to ``pay`` for a yes from a manager about that call; a yes from anyone else is refused."""
    table = {
        "schema": "machine/v1",
        "name": "asks",
        "params": ["digest"],
        "links": [
            {"from": CALL, "to": "asks.c", "role": "veto", "answers": ["hold", "allow"]},
            {"from": "dp_scheduler.resolved", "to": "asks.yes", "role": "veto", "answers": ["allow"]},
            {"from": "dp_scheduler.resolved", "to": "asks.other", "role": "veto", "answers": ["block"]},
        ],
        "vars": {"st": {"domain": ["none", "asked", "given"], "init": "none"}, "held": {"domain": "nat", "init": 0}},
        "observe": ["st", "held"],
        "inputs": {
            "c": {"when": "tool == 'pay'"},
            "yes": {"when": "answer == 'allow' and 'manager' in roles"},
            "other": {"when": "answer == 'allow'"},
        },
        "rules": [
            {"input": "c", "guard": "st == 'given' and held == digest", "set": {"st": "'none'"}, "out": "'allow'"},
            {
                "input": "c",
                "guard": "not (st == 'given' and held == digest)",
                "set": {"st": "'asked'", "held": "digest"},
                "out": "'hold'",
            },
            {"input": "yes", "guard": "st == 'asked' and held == digest", "set": {"st": "'given'"}},
            {"input": "yes", "guard": "not (st == 'asked' and held == digest)"},
            {"input": "other", "set": {"st": "'none'"}, "out": "'block'"},
        ],
    }
    (machine,) = hosting.tables_of(Tiny(table), {})
    return ImportedPolicies([machine])


class _Resolve:
    def __init__(self, resolution: Any, **context: Any) -> None:
        self.resolution = resolution
        self.operator_context = context or None


class _Held:
    def __init__(self, tool: str = "pay", **arguments: Any) -> None:
        self.context_data = {"op": "TOOL_CALL", "tool": tool, "arguments": arguments}


class _Choice:
    def __init__(self, value: str) -> None:
        self.value = value


def test_the_governance_plugin_offers_the_held_call_and_who_answered_and_refuses_a_yes_a_table_refuses() -> None:
    from mas.runtime.kernel.coupling import GovDecision

    rules = _asking()
    gov = ImportedGovernance(rules)
    assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
    # no identity at all
    verdict = gov.evaluate_hitl_resolve(_Held(amount=5), _Resolve(_Choice("ALLOW")))
    assert verdict and verdict[0] == GovDecision.BLOCK and "refuses this answer" in verdict[2]
    # roles as a text, a list, or the key "role"
    for context in ({"roles": "clerk"}, {"roles": ["clerk"]}, {"role": "clerk"}):
        assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
        verdict = gov.evaluate_hitl_resolve(_Held(amount=5), _Resolve(_Choice("ALLOW"), **context))
        assert verdict and verdict[0] == GovDecision.BLOCK
    # a manager, by text and by list, for the held call: accepted, and the call then goes through once
    for context in ({"roles": "manager", "operator_id": "ada"}, {"roles": ["x", "manager"]}):
        assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
        assert gov.evaluate_hitl_resolve(_Held(amount=5), _Resolve(_Choice("ALLOW"), **context)) is None
        assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "allow"
    # a manager's yes for another call is no yes for this one
    assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
    assert gov.evaluate_hitl_resolve(_Held(amount=9), _Resolve(_Choice("ALLOW"), roles=["manager"])) is None
    assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
    # a no is never offered as a refusal of its own: the kernel blocks the call
    assert gov.evaluate_hitl_resolve(_Held(amount=5), _Resolve(_Choice("BLOCK"), roles=["manager"])) is None
    # a hold the kernel rebuilt without its data offers an empty call
    assert gov.evaluate_hitl_resolve(object(), _Resolve("allow")) is not None


def test_an_answer_that_names_no_held_call_is_not_offered_to_the_tables() -> None:
    rules = _asking()
    assert rules.offer(CALL, {"tool": "pay", "args": {"amount": 5}}) == "hold"
    assert rules.offer("dp_scheduler.resolved", {"answer": "allow"}) == ""  # what the runtime's own plugin offers


def test_attach_puts_the_importer_s_set_and_plugin_on_a_kernel_once_and_before_any_table() -> None:
    from mas.runtime.boundary.gov.plugin import GovernancePluginChain
    from mas.runtime.kernel.orchestrator import RuntimeKernel

    kernel = RuntimeKernel()
    policies = hosting.attach(kernel)
    assert hosting.attach(kernel) is policies and kernel.policies is policies
    (table,) = hosting.tables_of(Tiny(), {})
    kernel.add_policy(table)
    chain = kernel.config.egress_governance_plugin
    assert isinstance(chain, GovernancePluginChain)
    assert [type(p).__name__ for p in chain.plugins] == ["PolicyGovernance", "ImportedGovernance", "_Profile"]
    late = RuntimeKernel()
    late.add_policy(table.machine)
    with pytest.raises(ValueError, match="before any policy table"):
        hosting.attach(late)


# ---- cases that are undone, forgotten and counted -------------------------------------------------------------------


def _order(rules: ImportedPolicies, order: str, event: str = CALL) -> str:
    return rules.offer(event, {"tool": "t", "args": {"order": order}})


def test_a_case_opened_in_a_step_that_is_undone_is_forgotten_with_it() -> None:
    rules = ImportedPolicies(hosting.tables_of(Tiny(_case_table()), {}))
    assert _order(rules, "o1") == "allow"
    snapshot = dict(rules.states)  # what a kernel takes when a step begins
    assert _order(rules, "o2") == "allow" and _order(rules, "o1") == "block"
    rules.states.update(snapshot)  # and puts back when the step is undone
    assert set(rules.encode()) == {"cased@o1"}
    assert _order(rules, "o2") == "allow" and _order(rules, "o1") == "block"


def test_a_checkpoint_without_a_case_forgets_it_and_frees_its_place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosting, "MAX_CASES", 2)
    rules = ImportedPolicies(hosting.tables_of(Tiny(_case_table()), {}))
    assert [_order(rules, o) for o in ("a", "b")] == ["allow", "allow"]
    assert _order(rules, "c") == "block"  # two cases in progress is the cap
    rules.decode({})
    assert rules.encode() == {} and _order(rules, "c") == "allow"


def test_a_case_back_at_its_initial_state_is_dropped_and_no_longer_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosting, "MAX_CASES", 1)
    table = {
        **_case_table(),
        "rules": [
            {"input": "c", "guard": "n == 'a'", "set": {"n": "'b'"}, "out": "'allow'"},
            {"input": "c", "guard": "n == 'b'", "set": {"n": "'a'"}, "out": "'block'"},
        ],
    }
    rules = ImportedPolicies(hosting.tables_of(Tiny(table), {}))
    assert [_order(rules, "x"), _order(rules, "y")] == ["allow", "block"]  # x is in progress: y has no place
    assert _order(rules, "x") == "block" and rules.encode() == {}  # x is back where it began: nothing is kept
    assert _order(rules, "y") == "allow"


def test_an_offer_reaches_one_case_however_many_are_open(monkeypatch: pytest.MonkeyPatch) -> None:
    rules = ImportedPolicies(hosting.tables_of(Tiny(_case_table()), {}))
    seen: list[int] = []
    real = hosting.PolicySet.offer

    def counting(self: Any, event: str, facts: Any) -> str:
        seen.append(1)
        return real(self, event, facts)

    monkeypatch.setattr(hosting.PolicySet, "offer", counting)
    for opened in (1, 300):
        for n in range(opened):
            _order(rules, f"o{n}")
        seen.clear()
        _order(rules, "o0")
        assert len(seen) == 2  # the set's own tables, and the one table of that case, whatever `opened` is
    assert len(rules.encode()) == 300


def test_a_table_of_an_importer_given_to_a_kernel_that_was_not_attached_is_refused_by_name() -> None:
    from mas.runtime.kernel.orchestrator import RuntimeKernel

    (table,) = hosting.tables_of(Tiny(), {})
    with pytest.raises(hosting.NotAttached, match=r"attach\(kernel\)"):
        RuntimeKernel().add_policy(table)
