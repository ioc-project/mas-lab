#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``odrl`` and ``bpmn`` importers: what they compile, what they refuse by name, and mutants the kit catches."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.plugins.policy_import.bpmn import BpmnImporter
from mas.library.standard.plugins.policy_import.bpmn_xml import DIAGRAM, MAS, MODEL, from_xml
from mas.library.standard.plugins.policy_import.common import atoms_of, disjoint
from mas.library.standard.plugins.policy_import.hosting import ImportedPolicies, read_document, tables_of
from mas.library.standard.plugins.policy_import.odrl import OdrlImporter
from mas.runtime.contracts.policy_importer import Unsupported
from mas.runtime.machines import spec
from mas.runtime.registry import get_registry
from mas.testkit.contracts.policy_importer import PolicyImporterSubject, run_invariants

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs" / "examples" / "refund_documents"
CALL, RESULT, RESOLVED = "dp_scheduler.call", "dp_scheduler.result", "dp_scheduler.resolved"


def call(tool: str, **args: Any) -> dict[str, Any]:
    return {"op": "TOOL_CALL", "tool": tool, "args": args}


def yes(tool: str, *roles: str, answer: str = "allow", **args: Any) -> dict[str, Any]:
    """A human's answer to the question held for ``tool(**args)``, as the host's resolve hook sees it."""
    return {"answer": answer, "tool": tool, "args": args, "roles": list(roles)}


def con(arg: str, op: str, value: Any) -> dict[str, Any]:
    return {"leftOperand": arg, "operator": op, "rightOperand": value}


def rule(target: str = "t", **more: Any) -> dict[str, Any]:
    return {"target": target, "action": "use", **more}


def odrl(**body: Any) -> ImportedPolicies:
    return ImportedPolicies(tables_of(OdrlImporter(), {"uid": "urn:test:p", **body}))


def refused(importer: Any, document: dict[str, Any], construct: str) -> None:
    with pytest.raises(Unsupported) as caught:
        importer.compile(document)
    assert construct in str(caught.value) and caught.value.construct == construct


# ---- odrl: what it compiles --------------------------------------------------------------------------------------


def test_the_shipped_example_documents_are_what_the_cards_say() -> None:
    rules = ImportedPolicies(tables_of(OdrlImporter(), read_document(EXAMPLE / "refund.policy.yaml")))
    assert rules.offer(CALL, call("refund", amount=40)) == "allow"
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "clerk", amount=250)) == "block"  # a clerk's yes is refused
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=250)) == ""
    assert rules.offer(CALL, call("refund", amount=250)) == "allow"
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"  # the yes covered one refund


def test_a_prohibition_wins_over_a_permission_and_a_tool_not_named_is_left_alone() -> None:
    rules = odrl(
        permission=[rule("t")],
        prohibition=[rule("t", constraint=[con("kind", "eq", "gift")])],
    )
    assert rules.offer(CALL, call("t", kind="book")) == "allow"
    assert rules.offer(CALL, call("t", kind="gift")) == "block"
    assert rules.offer(CALL, call("t")) == "block"  # the argument a prohibition reads is missing: not let through
    assert rules.offer(CALL, call("other")) == ""


def test_an_unconditional_prohibition_closes_the_tool_whatever_a_permission_says() -> None:
    rules = odrl(permission=[rule("t")], prohibition=[rule("t")])
    assert rules.offer(CALL, call("t", x=1)) == "block"


def test_a_tool_with_only_prohibitions_allows_what_they_do_not_forbid() -> None:
    rules = odrl(prohibition=[rule("t", constraint=[con("n", "isNoneOf", [1, 2])])])
    assert rules.offer(CALL, call("t", n=3)) == "block"  # the prohibition holds: n is none of 1 and 2
    assert rules.offer(CALL, call("t", n=1)) == "allow"  # nothing forbids it
    assert rules.offer(CALL, call("t")) == "block"  # the argument is missing: not let through


def test_every_operator_reads_as_it_says() -> None:
    cases = [
        ("eq", 5, [5], [4]),
        ("neq", 5, [4], [5]),
        ("lt", 5, [4], [5]),
        ("lteq", 5, [5], [6]),
        ("gt", 5, [6], [5]),
        ("gteq", 5, [5], [4]),
        ("isAnyOf", [1, 2], [2], [3]),
        ("isNoneOf", [1, 2], [3], [2]),
    ]
    for op, right, yes, no in cases:
        rules = odrl(permission=[rule("t", constraint=[con("n", op, right)])])
        assert rules.offer(CALL, call("t", n=yes[0])) == "allow", op
        assert rules.offer(CALL, call("t", n=no[0])) == "block", op


def test_a_text_compared_with_a_number_matches_nothing_so_the_call_is_refused() -> None:
    rules = odrl(permission=[rule("refund", constraint=[con("amount", "lteq", 100)])])
    assert rules.offer(CALL, call("refund", amount="ten")) == "block"


def test_the_forms_odrl_writes_a_name_in_are_read() -> None:
    document = {
        "@context": ["http://www.w3.org/ns/odrl.jsonld"],
        "@type": "Policy",
        "uid": "https://example.test/policies/",
        "permission": {"target": {"@id": "t"}, "action": "odrl:use", "uid": "r1"},
    }
    (table,) = OdrlImporter().compile(document)
    assert table["name"] == "odrl_policies"
    assert ImportedPolicies(tables_of(OdrlImporter(), document)).offer(CALL, call("t")) == "allow"


def test_two_tools_in_one_policy_and_the_question_they_share() -> None:
    rules = odrl(
        permission=[
            rule("a", duty=[{"action": "obtainConsent", "assignee": "owner"}]),
            rule("b"),
        ]
    )
    assert rules.offer(CALL, call("b")) == "allow"
    assert rules.offer(CALL, call("a")) == "hold"
    assert rules.offer(CALL, call("a")) == "hold"
    assert rules.offer(RESOLVED, yes("a", "owner")) == ""
    assert rules.offer(CALL, call("a")) == "allow"


def test_the_words_of_the_properties_name_the_rule_and_the_party() -> None:
    (table,) = [t.machine for t in tables_of(OdrlImporter(), read_document(EXAMPLE / "refund.policy.yaml"))]
    words = " ".join(p.doc for p in table.properties)
    assert "amount is more than 100" in words and "a manager said yes" in words and "At most" not in words
    assert all(p.doc[0].isupper() for p in table.properties)


# ---- odrl: what it refuses, by name --------------------------------------------------------------------------------

ODRL_REFUSED = [
    ("obligation", {"obligation": [{"action": "inform"}]}),
    ("Agreement", {"@type": "Agreement", "permission": [rule()]}),
    ("@context", {"@context": "http://example.test/other", "permission": [rule()]}),
    ("conflict", {"conflict": "perm", "permission": [rule()]}),
    ("assigner", {"permission": [rule(assigner="x")]}),
    ("remedy", {"prohibition": [rule(remedy=[])]}),
    ("duty", {"prohibition": [rule(duty=[{"action": "obtainConsent"}])]}),
    ("or", {"permission": [rule(constraint=[{"or": []}])]}),
    ("unit", {"permission": [rule(constraint=[{**con("n", "eq", 1), "unit": "eur"}])]}),
    ("distribute", {"permission": [{"target": "t", "action": "distribute"}]}),
    ("isAllOf", {"permission": [rule(constraint=[con("n", "isAllOf", [1])])]}),
    ("odrl:dateTime", {"permission": [rule(constraint=[con("odrl:dateTime", "lt", 5)])]}),
    ("class", {"permission": [rule(constraint=[con("class", "eq", 5)])]}),
    ("rightOperand", {"permission": [rule(constraint=[{"leftOperand": "n", "operator": "eq"}])]}),
    ("{'@value': 5}", {"permission": [rule(constraint=[con("n", "eq", {"@value": 5})])]}),
    ("True", {"permission": [rule(constraint=[con("n", "eq", True)])]}),
    ("5", {"permission": [rule(constraint=[con("n", "isAnyOf", 5)])]}),
    ("[]", {"permission": [rule(constraint=[con("n", "isAnyOf", [])])]}),
    ("{'x': 1}", {"permission": [rule(constraint=[con({"x": 1}, "eq", 1)])]}),  # a name that is not a name
    ("target", {"permission": [{"action": "use"}]}),
    ("list", {"permission": [[1]]}),
    ("inform", {"permission": [rule(duty=[{"action": "inform"}])]}),
    ("constraint", {"permission": [rule(duty=[{"action": "obtainConsent", "constraint": []}])]}),
    ("duty", {"permission": [rule(duty=[{"action": "obtainConsent"}, {"action": "obtainConsent"}])]}),
    (
        "assignee",
        {
            "permission": [
                rule("a", duty=[{"action": "obtainConsent", "assignee": "x"}]),
                rule("b", duty=[{"action": "obtainConsent", "assignee": "y"}]),
            ]
        },
    ),
    ("a_b, a-b", {"permission": [rule("a_b"), rule("a-b")]}),
    ("permission", {"uid": "urn:x"}),
]


@pytest.mark.parametrize(("construct", "document"), ODRL_REFUSED, ids=[c for c, _ in ODRL_REFUSED])
def test_odrl_refuses_what_it_does_not_understand_and_names_it(construct: str, document: dict[str, Any]) -> None:
    refused(OdrlImporter(), document, construct)


def test_odrl_refuses_a_document_that_is_not_a_mapping() -> None:
    with pytest.raises(Unsupported, match="not a mapping"):
        OdrlImporter().compile([1])  # type: ignore[arg-type]


# ---- bpmn ----------------------------------------------------------------------------------------------------------


def flow(src: str, dst: str, cond: str = "") -> dict[str, str]:
    return {"sourceRef": src, "targetRef": dst, **({"conditionExpression": cond} if cond else {})}


def process(**body: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"startEvent": [{"id": "s"}], "endEvent": [{"id": "e"}]}
    return {"process": {**base, **body}}


def task(i: str, tool: str | None = None) -> dict[str, str]:
    return {"id": i, "implementation": tool or i}


def bpmn_rules(document: dict[str, Any]) -> ImportedPolicies:
    return ImportedPolicies(tables_of(BpmnImporter(), document))


def test_the_shipped_workflow_document_makes_refund_wait_for_the_lookup() -> None:
    rules = bpmn_rules(read_document(EXAMPLE / "refund.workflow.yaml"))
    assert rules.offer(CALL, call("refund", amount=1)) == "block"
    assert rules.offer(CALL, call("lookup_order")) == "allow"
    assert rules.offer(RESULT, {"tool": "lookup_order", "args": {}, "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=1)) == "allow"
    assert rules.offer(RESULT, {"tool": "refund", "args": {"amount": 1}, "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=1)) == "block"  # one run of the process
    assert rules.offer(CALL, call("search")) == ""


def test_a_gateway_chooses_by_the_arguments_and_a_user_task_waits_for_a_yes() -> None:
    document = process(
        serviceTask=[task("a"), task("pay", "refund")],
        userTask=[{"id": "u", "name": "manager", "role": "manager"}],
        exclusiveGateway=[{"id": "g"}],
        sequenceFlow=[
            flow("s", "a"),
            flow("a", "g"),
            flow("g", "pay", "args.amount <= 100"),
            flow("g", "u", "args.amount > 100"),
            flow("u", "pay"),
            flow("pay", "e"),
        ],
    )
    rules = bpmn_rules(document)
    assert rules.offer(CALL, call("a")) == "allow"
    assert rules.offer(RESULT, {"tool": "a", "args": {}, "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=500)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "clerk", amount=500)) == "block"
    assert rules.offer(CALL, call("refund", amount=500)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=500)) == ""
    assert rules.offer(CALL, call("refund", amount=500)) == "allow"
    assert rules.offer(CALL, call("refund", amount=500)) == "hold"  # the yes covered that one call
    assert rules.offer(CALL, call("refund", amount=5)) == "allow"  # a small refund never waits
    assert rules.offer(CALL, call("refund")) == "block"  # no amount: no way matches


def test_a_process_can_loop_through_a_task_and_still_end() -> None:
    document = process(
        serviceTask=[task("a")],
        exclusiveGateway=[{"id": "g"}],
        sequenceFlow=[
            flow("s", "a"),
            flow("a", "g"),
            flow("g", "a", "args.again == 1"),
            flow("g", "e", "args.again == 0"),
        ],
    )
    (table,) = [t.machine for t in tables_of(BpmnImporter(), document)]
    assert spec.check_properties(table) == []
    rules = ImportedPolicies([table])
    assert rules.offer(CALL, call("a", again=1)) == "allow"
    rules.offer(RESULT, {"tool": "a", "args": {"again": 1}, "ok": True})
    assert rules.offer(CALL, call("a", again=1)) == "allow"  # again: the loop


def test_a_gateway_can_lead_to_the_end_and_to_more_work() -> None:
    document = process(
        serviceTask=[task("a"), task("b")],
        exclusiveGateway=[{"id": "g"}],
        sequenceFlow=[
            flow("s", "a"),
            flow("a", "g"),
            flow("g", "b", "args.more"),
            flow("g", "e", "not args.more"),
            flow("b", "e"),
        ],
    )
    (table,) = [t.machine for t in tables_of(BpmnImporter(), document)]
    assert spec.check_properties(table) == []


BPMN_REFUSED = [
    ("parallelGateway", {"process": {"parallelGateway": [{"id": "p"}]}}),
    ("default", {"process": {"exclusiveGateway": [{"id": "g", "default": "f"}]}}),
    (
        "parallelGateway",
        {"xml": f'<definitions xmlns="{MODEL}"><process><parallelGateway id="p"/></process></definitions>'},
    ),
    ("flows", {"process": {"sequenceFlow": [{"id": "f", "sourceRef": "s", "targetRef": "e", "flows": 1}]}}),
    ("implementation", process(serviceTask=[{"id": "t", "implementation": 5}])),
    ("implementation", process(serviceTask=[{"id": "t"}])),
    ("s", process(serviceTask=[task("s")])),  # an id used twice
    ("", process(serviceTask=[{"id": "", "implementation": "x"}])),
    ("s -> nowhere", process(sequenceFlow=[flow("s", "nowhere")])),
    ("conditionExpression", process(serviceTask=[task("a")], sequenceFlow=[flow("s", "a", "args.x > 1")])),
    (
        "len(args.x) > 1",
        process(
            serviceTask=[task("a")],
            exclusiveGateway=[{"id": "g"}],
            sequenceFlow=[flow("s", "g"), flow("g", "a", "len(args.x) > 1"), flow("g", "e", "args.x > 1")],
        ),
    ),
    (
        "tool == 'a'",
        process(
            serviceTask=[task("a")],
            exclusiveGateway=[{"id": "g"}],
            sequenceFlow=[flow("s", "g"), flow("g", "a", "tool == 'a'"), flow("g", "e", "args.x > 1")],
        ),
    ),
    (
        "args.x >",
        process(
            serviceTask=[task("a")],
            exclusiveGateway=[{"id": "g"}],
            sequenceFlow=[flow("s", "g"), flow("g", "a", "args.x >"), flow("g", "e", "args.x > 1")],
        ),
    ),
    ("5", process(sequenceFlow=[{"sourceRef": "s", "targetRef": "e", "conditionExpression": 5}])),
    ("startEvent", {"process": {"endEvent": [{"id": "e"}]}}),
    ("endEvent", {"process": {"startEvent": [{"id": "s"}]}}),
    ("e", process(sequenceFlow=[flow("s", "e"), flow("e", "s")])),
    ("a", process(serviceTask=[task("a")], sequenceFlow=[flow("s", "a")])),  # a task with no flow out
    ("g", process(exclusiveGateway=[{"id": "g"}], sequenceFlow=[flow("s", "g"), flow("g", "e", "args.x > 1")])),
    (
        "g",
        process(
            serviceTask=[task("a")],
            exclusiveGateway=[{"id": "g"}],
            sequenceFlow=[flow("s", "g"), flow("g", "a", "args.x > 1"), flow("g", "e"), flow("a", "e")],
        ),
    ),
    (
        "g",
        process(
            exclusiveGateway=[{"id": "g"}, {"id": "h"}],
            sequenceFlow=[
                flow("s", "g"),
                flow("g", "h", "args.x > 1"),
                flow("g", "e", "args.x <= 1"),
                flow("h", "g", "args.y > 1"),
                flow("h", "e", "args.y <= 1"),
            ],
        ),
    ),
    (
        "u2",
        process(
            userTask=[{"id": "u1"}, {"id": "u2"}], sequenceFlow=[flow("s", "u1"), flow("u1", "u2"), flow("u2", "e")]
        ),
    ),
    (
        "a",
        process(
            serviceTask=[task("a"), task("b", "a")],
            exclusiveGateway=[{"id": "g"}],
            sequenceFlow=[
                flow("s", "g"),
                flow("g", "a", "args.x > 1"),
                flow("g", "b", "args.x > 1"),
                flow("a", "e"),
                flow("b", "e"),
            ],
        ),
    ),
    (
        "id",
        process(
            serviceTask=[task("a-b"), task("a_b")],
            sequenceFlow=[flow("s", "a-b"), flow("a-b", "a_b"), flow("a_b", "e")],
        ),
    ),
    (
        "a-b, a_b",
        process(
            serviceTask=[task("t1", "a-b"), task("t2", "a_b")],
            sequenceFlow=[flow("s", "t1"), flow("t1", "t2"), flow("t2", "e")],
        ),
    ),
    ("process", {}),
    ("x", {"process": {"x": 1}}),
    ("process", {"process": ["x"]}),
]


@pytest.mark.parametrize(
    ("construct", "document"), BPMN_REFUSED, ids=[f"{i}-{c}" for i, (c, _) in enumerate(BPMN_REFUSED)]
)
def test_bpmn_refuses_what_it_does_not_understand_and_names_it(construct: str, document: dict[str, Any]) -> None:
    refused(BpmnImporter(), document, construct)


# ---- the registry and the kit --------------------------------------------------------------------------------------


def test_the_registry_has_both_importers_under_their_kind() -> None:
    registry = get_registry()
    assert registry.resolve_by_type("policy_importer", "odrl").load_class() is OdrlImporter
    assert registry.resolve_by_type("policy_importer", "mas.policy_importer.bpmn").load_class() is BpmnImporter


@pytest.mark.parametrize("importer", [OdrlImporter, BpmnImporter])
def test_the_kit_holds_for_each_importer(importer: type) -> None:
    rows = run_invariants(PolicyImporterSubject(importer, importer.__name__))
    assert [r[2] for r in rows] == ["ok"] * len(rows), rows


# ---- mutants of the real importers: a generator bug is caught by the kit, not by luck -------------------------------


def _mutant(base: type, change: Any) -> type:
    class Mutant(base):  # type: ignore[valid-type, misc]
        def compile(self, document):
            tables = super().compile(document)
            for table in tables:
                change(table)
            return tables

    return Mutant


def _hold_becomes_allow(table: dict[str, Any]) -> None:
    for r in table["rules"]:
        if r.get("out") == "'hold'":
            r["out"] = "'allow'"


def _no_refusal(table: dict[str, Any]) -> None:
    for r in table["rules"]:
        if "otherwise" in r["input"] or r["input"].startswith("call_") and "'block'" in r.get("out", ""):
            r["out"] = "'allow'"


def _no_properties(table: dict[str, Any]) -> None:
    table["properties"] = {}


def _a_yes_is_kept(table: dict[str, Any]) -> None:
    for r in table["rules"]:
        r.get("set", {}).pop("approval", None) if r.get("out") == "'allow'" else None


def _forget_the_hook(table: dict[str, Any]) -> None:
    table["links"] = [lk for lk in table["links"] if lk["from"] != "dp_scheduler.result"]
    table["inputs"] = {k: v for k, v in table["inputs"].items() if not k.startswith("returned_")}
    table["rules"] = [r for r in table["rules"] if not r["input"].startswith("returned_")]


def _verdicts(cls: type) -> dict[str, str]:
    return {r[0]: r[2] for r in run_invariants(PolicyImporterSubject(cls, cls.__name__))}


@pytest.mark.parametrize(
    ("base", "change", "inv"),
    [
        (OdrlImporter, _hold_becomes_allow, "PI-03"),
        (OdrlImporter, _hold_becomes_allow, "PI-06"),
        (OdrlImporter, _no_refusal, "PI-06"),
        (OdrlImporter, _no_properties, "PI-03"),
        (OdrlImporter, _a_yes_is_kept, "PI-03"),
        (BpmnImporter, _hold_becomes_allow, "PI-06"),
        (BpmnImporter, _no_refusal, "PI-03"),
        (BpmnImporter, _no_properties, "PI-03"),
        (BpmnImporter, _a_yes_is_kept, "PI-03"),
        (BpmnImporter, _forget_the_hook, "PI-06"),
    ],
)
def test_a_broken_generator_is_caught(base: type, change: Any, inv: str) -> None:
    assert _verdicts(_mutant(base, change))[inv] == "fail"


def test_an_importer_that_drops_an_unknown_key_is_caught() -> None:
    class Drops(OdrlImporter):
        def compile(self, document):
            return super().compile({k: v for k, v in copy.deepcopy(document).items() if k in ("permission", "uid")})

    assert _verdicts(Drops)["PI-07"] == "fail"
    assert _verdicts(Drops)["PI-08"] == "fail"


# ---- the limits that became code ----------------------------------------------------------------------------------


def refund_rules() -> ImportedPolicies:
    return ImportedPolicies(tables_of(OdrlImporter(), read_document(EXAMPLE / "refund.policy.yaml")))


def test_a_yes_from_one_who_is_not_the_role_is_refused_and_a_missing_identity_too() -> None:
    rules = refund_rules()
    for roles in ((), ("clerk",), ("clerk", "intern")):
        assert rules.offer(CALL, call("refund", amount=250)) == "hold"
        assert rules.offer(RESOLVED, yes("refund", *roles, amount=250)) == "block"
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "clerk", "manager", amount=250)) == ""
    assert rules.offer(CALL, call("refund", amount=250)) == "allow"


def test_a_yes_for_another_call_changes_nothing_and_a_larger_amount_asks_again() -> None:
    rules = refund_rules()
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=900)) == ""  # asked about 900, not about 250
    assert rules.offer(RESOLVED, yes("search", "manager", amount=250)) == ""
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"  # still no yes
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=250)) == ""
    assert rules.offer(CALL, call("refund", amount=900)) == "hold"  # the yes was for 250
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"  # and asking about 900 dropped it
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=250)) == ""
    assert rules.offer(CALL, call("refund", amount=250)) == "allow"
    assert rules.offer(CALL, call("refund", amount=250)) == "hold"  # spent


def test_a_duty_without_a_role_still_takes_any_yes_for_the_held_call() -> None:
    rules = odrl(permission=[rule("a", duty=[{"action": "obtainConsent"}])])
    assert rules.offer(CALL, call("a", n=1)) == "hold"
    assert rules.offer(RESOLVED, yes("a", n=2)) == ""
    assert rules.offer(CALL, call("a", n=1)) == "hold"
    assert rules.offer(RESOLVED, yes("a", n=1)) == ""
    assert rules.offer(CALL, call("a", n=1)) == "allow"


BUDGET = {
    "mas:variables": {"refunded": {"type": "nat", "add": {"tool": "refund", "argument": "amount"}}},
    "permission": [rule("refund", constraint=[con("refunded", "lteq", 300)])],
}


def test_a_constraint_reads_the_total_so_far_and_only_ok_results_count() -> None:
    rules = odrl(**BUDGET)
    ok = {**call("refund", amount=200), "ok": True}
    assert rules.offer(CALL, call("refund", amount=200)) == "allow"
    assert rules.offer(RESULT, {**ok, "ok": False}) == ""
    assert rules.offer(CALL, call("refund", amount=200)) == "allow"
    assert rules.offer(RESULT, ok) == "allow"
    assert rules.offer(CALL, call("refund", amount=200)) == "allow"  # 200 so far is under 300
    assert rules.offer(RESULT, ok) == "allow"
    assert rules.offer(CALL, call("refund", amount=1)) == "block"
    assert rules.offer(RESULT, {"tool": "search", "args": {}, "ok": True}) == ""


def test_an_amount_that_is_not_a_whole_number_counts_in_the_unsafe_direction() -> None:
    rules = odrl(**BUDGET)
    assert rules.offer(RESULT, {**call("refund", amount=0.5), "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=299)) == "allow"  # 0.5 counts as 1
    assert rules.offer(RESULT, {**call("refund", amount="lots"), "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=1)) == "block"  # an amount that is no number closes the budget


@pytest.mark.parametrize(
    ("construct", "variables"),
    [
        ("text", {"refunded": {"type": "text", "add": {"tool": "refund", "argument": "amount"}}}),
        ("refunded", {"refunded": {"type": "nat"}}),
        ("refunded", {"refunded": {"type": "nat", "add": {"tool": "refund", "argument": "amount"}, "more": 1}}),
        ("refunded", [1]),
    ],
)
def test_a_variable_that_is_not_a_declared_counter_is_refused_by_name(construct: str, variables: Any) -> None:
    with pytest.raises(Unsupported):
        OdrlImporter().compile({"mas:variables": variables, "permission": [rule("refund")]})


def test_the_same_tool_under_overlapping_budgets_is_refused_and_disjoint_ones_are_read() -> None:
    doc = {
        **BUDGET,
        "permission": [
            rule("refund", constraint=[con("refunded", "lteq", 300), con("kind", "eq", "a")]),
            rule("refund", constraint=[con("kind", "eq", "b")]),
        ],
    }
    assert odrl(**doc).offer(CALL, call("refund", kind="b", amount=5)) == "allow"
    doc["permission"][1]["constraint"] = [con("kind", "neq", "b")]
    refused(OdrlImporter(), {"uid": "x", **doc}, "refund")


def test_atoms_and_disjointness() -> None:
    assert atoms_of("args.x > 1 and args.y == 'a'") == [("x", ">", 1), ("y", "==", "a")]
    assert atoms_of("not (args.x > 1)") == [("x", "<=", 1)]
    assert atoms_of("args.x in (1, 2)") == [("x", "in", (1, 2))]
    for odd in ("args.x > 1 or args.y", "len(args.x) > 1", "args.x > args.y", "not (args.x > 1 and args.y)", "x >"):
        assert atoms_of(odd) is None
    assert disjoint([("n", ">", 5)], [("n", "<=", 5)])
    assert not disjoint([("n", ">", 5)], [("n", "<", 10)])
    assert disjoint([("n", "==", 1)], [("n", "in", (2, 3))])
    assert disjoint([("n", "==", "a")], [("n", ">", 5)])  # a text is not more than a number
    assert not disjoint([("n", "==", 1)], [("m", "==", 2)])  # different arguments are independent


def gateway_process(*flows: dict[str, str], default: str = "") -> dict[str, Any]:
    gate = {"id": "g", **({"default": default} if default else {})}
    return process(
        serviceTask=[task("big"), task("small")],
        exclusiveGateway=[gate],
        sequenceFlow=[flow("s", "g"), *flows, flow("big", "e"), flow("small", "e")],
    )


def test_a_gateway_tries_its_flows_in_document_order_so_overlapping_conditions_do_not_overlap() -> None:
    rules = bpmn_rules(
        gateway_process(flow("g", "big", "args.n > 5"), flow("g", "small", "args.n < 10"))  # both hold for 7
    )
    assert rules.offer(CALL, call("big", n=7)) == "allow"
    assert rules.offer(CALL, call("small", n=7)) == "block"  # the first flow that holds is the one taken
    assert rules.offer(CALL, call("small", n=3)) == "allow"
    assert rules.offer(CALL, call("small", n=30)) == "block"  # neither holds and there is no default


def test_a_default_flow_is_taken_when_no_condition_holds_wherever_it_is_written() -> None:
    other = {"id": "d", "sourceRef": "g", "targetRef": "small"}
    for flows in ([flow("g", "big", "args.n > 5"), other], [other, flow("g", "big", "args.n > 5")]):
        rules = bpmn_rules(gateway_process(*flows, default="d"))
        assert rules.offer(CALL, call("big", n=7)) == "allow"
        assert rules.offer(CALL, call("small", n=7)) == "block"
        assert rules.offer(CALL, call("small", n=1)) == "allow"


def test_conditions_that_cannot_be_told_apart_are_refused_naming_the_tool() -> None:
    document = process(
        serviceTask=[task("a", "t"), task("b", "t")],
        exclusiveGateway=[{"id": "g", "default": "d"}],
        sequenceFlow=[
            flow("s", "g"),
            flow("g", "a", "args.x > 1 or args.y > 1"),
            {"id": "d", "sourceRef": "g", "targetRef": "b"},
            flow("a", "e"),
            flow("b", "e"),
        ],
    )
    refused(BpmnImporter(), document, "t")


def orders() -> ImportedPolicies:
    document = process(
        serviceTask=[task("pick"), task("ship")],
        sequenceFlow=[flow("s", "pick"), flow("pick", "ship"), flow("ship", "e")],
    )
    document["process"]["case"] = "order"
    return bpmn_rules(document)


def test_each_case_has_its_own_position_in_the_process() -> None:
    rules = orders()
    assert rules.offer(CALL, call("pick", order="o1")) == "allow"
    assert rules.offer(RESULT, {**call("pick", order="o1"), "ok": True}) == "allow"
    assert rules.offer(CALL, call("ship", order="o2")) == "block"  # o2 has not been picked
    assert rules.offer(CALL, call("ship", order="o1")) == "allow"
    assert rules.offer(CALL, call("ship")) == "block"  # no case, no instance
    assert rules.offer(RESULT, {**call("pick", order="o2"), "ok": True}) == "allow"
    assert rules.offer(CALL, call("ship", order="o2")) == "allow"
    again = orders()
    again.decode(rules.encode())
    assert (
        again.offer(CALL, call("ship", order="o1")) == "allow"
        and again.offer(CALL, call("ship", order="o3")) == "block"
    )


def test_user_tasks_that_ask_different_roles_are_refused() -> None:
    document = process(
        serviceTask=[task("a"), task("b")],
        userTask=[{"id": "u1", "role": "manager"}, {"id": "u2", "role": "auditor"}],
        sequenceFlow=[
            flow("s", "u1"),
            flow("u1", "a"),
            flow("a", "u2"),
            flow("u2", "b"),
            flow("b", "e"),
        ],
    )
    refused(BpmnImporter(), document, "role")


def test_a_case_that_is_not_an_argument_name_is_refused() -> None:
    document = process(serviceTask=[task("a")], sequenceFlow=[flow("s", "a"), flow("a", "e")])
    document["process"]["case"] = "not a name"
    refused(BpmnImporter(), document, "not a name")


# ---- bpmn xml: the same subset, read with a parser that expands nothing ---------------------------------------------


def xml(body: str, attrs: str = "") -> str:
    return f'<definitions xmlns="{MODEL}" xmlns:mas="{MAS}">{body}</definitions>'


REFUND_XML = """<?xml version="1.0"?>
<definitions xmlns="%s" xmlns:mas="%s" xmlns:bpmndi="%s">
  <process id="refunds" mas:case="order">
    <startEvent id="s"><outgoing>f1</outgoing></startEvent>
    <serviceTask id="look" name="look it up" implementation="lookup_order">
      <incoming>f1</incoming><outgoing>f2</outgoing></serviceTask>
    <exclusiveGateway id="g" default="f4">
      <incoming>f2</incoming><outgoing>f3</outgoing><outgoing>f4</outgoing></exclusiveGateway>
    <userTask id="u" mas:role="manager"><incoming>f3</incoming><outgoing>f5</outgoing></userTask>
    <serviceTask id="pay" implementation="refund">
      <incoming>f4</incoming><incoming>f5</incoming><outgoing>f6</outgoing></serviceTask>
    <endEvent id="e"><incoming>f6</incoming></endEvent>
    <sequenceFlow id="f1" sourceRef="s" targetRef="look"/>
    <sequenceFlow id="f2" sourceRef="look" targetRef="g"/>
    <sequenceFlow id="f3" sourceRef="g" targetRef="u">
      <conditionExpression xsi:type="tFormalExpression"
          xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">args.amount &gt; 100</conditionExpression>
    </sequenceFlow>
    <sequenceFlow id="f4" sourceRef="g" targetRef="pay"/>
    <sequenceFlow id="f5" sourceRef="u" targetRef="pay"/>
    <sequenceFlow id="f6" sourceRef="pay" targetRef="e"/>
  </process>
  <bpmndi:BPMNDiagram id="d"><bpmndi:BPMNPlane id="p"><bpmndi:BPMNShape id="x"/></bpmndi:BPMNPlane></bpmndi:BPMNDiagram>
</definitions>""" % (MODEL, MAS, DIAGRAM)


def test_a_bpmn_xml_file_compiles_to_what_the_same_mapping_does(tmp_path: Path) -> None:
    path = tmp_path / "refund.bpmn"
    path.write_text(REFUND_XML, encoding="utf-8")
    document = read_document(path)
    assert list(document) == ["xml"]
    rules = ImportedPolicies(tables_of(BpmnImporter(), document))
    ids = {"order": "o1"}
    assert rules.offer(CALL, call("refund", amount=5, **ids)) == "block"
    assert rules.offer(CALL, call("lookup_order", **ids)) == "allow"
    assert rules.offer(RESULT, {**call("lookup_order", **ids), "ok": True}) == "allow"
    assert rules.offer(CALL, call("refund", amount=250, **ids)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "clerk", amount=250, **ids)) == "block"
    assert rules.offer(CALL, call("refund", amount=250, **ids)) == "hold"
    assert rules.offer(RESOLVED, yes("refund", "manager", amount=250, **ids)) == ""
    assert rules.offer(CALL, call("refund", amount=250, **ids)) == "allow"
    assert from_xml(REFUND_XML)["case"] == "order"


XML_REFUSED = [
    ("DOCTYPE", '<!DOCTYPE d [<!ENTITY x "y">]><definitions xmlns="%s"/>' % MODEL),
    ("DOCTYPE", '<!DOCTYPE d SYSTEM "http://127.0.0.1:9/x.dtd"><definitions xmlns="%s"/>' % MODEL),
    ("xml", "<definitions"),
    ("xml", ""),
    ("definitions", '<definitions xmlns="urn:other"><process/></definitions>'),
    ("collaboration", xml("<collaboration id='c'/>")),
    ("process", xml("")),
    ("process", xml("<process/><process/>")),
    ("parallelGateway", xml('<process><parallelGateway id="p"/></process>')),
    ("documentation", xml('<process><startEvent id="s"><documentation>x</documentation></startEvent></process>')),
    ("script", xml('<process><serviceTask id="t" implementation="t"><script/></serviceTask></process>')),
    ("urn:other x", xml('<process><startEvent id="s" xmlns:o="urn:other" o:x="1"/></process>').replace("o:x", "o:x")),
    (
        "conditionExpression",
        xml(
            '<process><startEvent id="s"/><endEvent id="e"/><sequenceFlow id="f" sourceRef="s" targetRef="e">'
            "<conditionExpression/><conditionExpression/></sequenceFlow></process>"
        ),
    ),
    ("incoming", xml('<process><startEvent id="s"><incoming>nope</incoming></startEvent></process>')),
    ("outgoing", xml('<process><startEvent id="s"><outgoing>nope</outgoing></startEvent></process>')),
    (
        "incoming",
        xml(
            '<process><startEvent id="s"><outgoing>f</outgoing></startEvent><endEvent id="e"/>'
            '<sequenceFlow id="f" sourceRef="e" targetRef="s"/></process>'
        ),
    ),
]


@pytest.mark.parametrize(("construct", "text"), XML_REFUSED, ids=[f"{i}-{c}" for i, (c, _) in enumerate(XML_REFUSED)])
def test_xml_refuses_what_it_does_not_read_and_names_it(construct: str, text: str) -> None:
    with pytest.raises(Unsupported) as caught:
        BpmnImporter().compile({"xml": text})
    assert caught.value.construct == construct or construct in str(caught.value)


def test_an_entity_is_not_expanded_and_nothing_is_fetched(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    text = (
        f'<!DOCTYPE d [<!ENTITY x SYSTEM "file://{secret}">]>'
        f'<definitions xmlns="{MODEL}"><process id="&x;"/></definitions>'
    )
    with pytest.raises(Unsupported) as caught:
        BpmnImporter().compile({"xml": text})
    assert "TOPSECRET" not in str(caught.value)
    bomb = '<!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><definitions xmlns="%s"/>' % MODEL
    with pytest.raises(Unsupported):
        BpmnImporter().compile({"xml": bomb})


def test_a_document_is_the_process_or_the_xml_not_both_and_not_neither() -> None:
    for document, construct in (({}, "process"), ({"process": {}, "xml": "<a/>"}, "xml")):
        refused(BpmnImporter(), document, construct)
    with pytest.raises(Unsupported, match="not a mapping"):
        BpmnImporter().compile({"process": 5})


def _yes_ignores_the_held_call(table: dict[str, Any]) -> None:
    for r in table["rules"]:
        if r["input"] == "human_yes":
            r["guard"] = r["guard"].replace("digest == held", "True")


def _no_role_check(table: dict[str, Any]) -> None:
    for spec_ in table["inputs"].values():
        spec_["when"] = spec_["when"].replace(" and 'manager' in roles", "").replace(" and 'owner' in roles", "")


def _first_match_forgotten(table: dict[str, Any]) -> None:
    table["inputs"] = {k: {**v, "when": v["when"].replace("(not (", "((")} for k, v in table["inputs"].items()}


def _case_dropped(table: dict[str, Any]) -> None:
    table.pop("case", None)


@pytest.mark.parametrize("change", [_yes_ignores_the_held_call, _no_role_check])
def test_the_cases_of_the_policy_catch_a_yes_that_forgets_the_call_or_the_role(change: Any) -> None:
    assert _verdicts(_mutant(OdrlImporter, change))["PI-06"] == "fail"


def test_the_cases_catch_a_first_match_that_forgets_the_earlier_flows_and_a_case_that_is_dropped() -> None:
    assert _verdicts(_mutant(BpmnImporter, _first_match_forgotten))["PI-06"] == "fail"
    assert _verdicts(_mutant(BpmnImporter, _case_dropped))["PI-06"] == "fail"


# ---- the worked example ----------------------------------------------------------------------------------------


def test_the_worked_example_shows_a_refused_refund_and_an_approved_one() -> None:
    spec_ = importlib.util.spec_from_file_location("refund_documents_run", EXAMPLE / "run.py")
    assert spec_ and spec_.loader
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    assert module.run() == {
        "refund before the order is looked up": {"tools_that_ran": [], "manager_asked": False},
        "manager says no": {"tools_that_ran": ["lookup_order"], "manager_asked": True},
        "manager says yes": {"tools_that_ran": ["lookup_order", "refund"], "manager_asked": True},
        "a clerk says yes": {"tools_that_ran": ["lookup_order"], "manager_asked": True},
    }
