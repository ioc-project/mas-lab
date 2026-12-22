#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The invariants plug onto the properties of a whole machine or MAS: each property names the invariants it needs of
each kind on its path and the assumption each makes of the kernel. ``verify`` says a property is guaranteed only when
every plugin on its path certifies them, and names a property no invariant covers."""

from __future__ import annotations

import pytest
from mas.testkit import catalog, certify, verify
from test_certify_verify import GOOD


def _plugin(kind: str, verdicts: dict[str, str], outside=(), name: str = "p") -> dict:
    return {
        "kind": kind,
        "name": name,
        "ref": None,
        "state": "certified",
        "verdicts": verdicts,
        "outside": list(outside),
    }


def _agent(*plugins: dict, parts: tuple[dict, ...] = ()) -> dict:
    return {"plugins": list(plugins), "machines": {"parts": [*parts]}}


def _part(name: str, verdicts: dict[str, str]) -> dict:
    return {"name": name, "state": "certified", "verdicts": verdicts, "outside": []}


def _all_ok(kind: str) -> dict[str, str]:
    return {i: "ok" for i in catalog.invariants_of(kind)}


def _state(rows: list[dict], pid: str) -> dict:
    return next(r for r in rows if r["id"] == pid)


def test_the_map_equals_the_kits() -> None:
    assert catalog.map_problems() == []
    assert set(catalog.mas_properties()) >= {
        "turn_ends",
        "no_message_lost",
        "paused_sends_nothing",
        "every_call_judged",
    }


def test_an_invariant_says_which_property_it_supports_and_what_it_assumes_of_the_kernel() -> None:
    assert catalog.supports("design_pattern", "DP-10") == [
        {"property": "every_call_judged", "assumes": "kernel_judges_every_call"}
    ]
    assert {s["property"] for s in catalog.supports("design_pattern", "DP-36")} == {
        "every_call_judged",
        "only_declared_apis",
    }
    assert catalog.supports("scheduler", "SC-01") == []  # it checks the contract of its own kind
    named, local, every = catalog.supported()
    assert 0 < named < every
    assert named + local == every  # every invariant names a property or is marked local
    assert "scheduler kind itself" in (catalog.local_reason("scheduler", "SC-01") or "")
    assert catalog.local_reason("design_pattern", "DP-10") is None  # a property names it
    assert "send stack" in (catalog.local_reason("identity_scheme", "IS-52") or "")  # an explicit entry


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (
            lambda p, a: p["turn_ends"]["needs"].append(
                {"kind": "nope", "invariants": ["X-1"], "assumes": "kernel_ceiling"}
            ),
            "kind 'nope' has no contract",
        ),
        (lambda p, a: p["turn_ends"]["needs"][1].update(invariants=["DP-99"]), "design_pattern has no invariant DP-99"),
        (lambda p, a: p["turn_ends"]["needs"][1].update(assumes="luck"), "assumes 'luck', which is not declared"),
        (lambda p, a: p["turn_ends"].pop("mutant"), "must name the kernel mutant"),
        (lambda p, a: p["every_call_judged"].pop("needs"), "no invariant covers it"),
        (lambda p, a: p["delegated_budget_conserved"].update(whole_mas=["WM-99"]), "does not have"),
        (lambda p, a: p["delegated_budget_conserved"].update(gap="x"), "no needs and no gap beside it"),
        (lambda p, a: p["delegated_budget_conserved"].update(assumes=["luck"]), "assumes 'luck'"),
        (lambda p, a: p["delegated_budget_conserved"].update(level="machine"), "not of a table"),
        (lambda p, a: p["every_call_judged"].update(gap="x"), "has invariants and a gap reason"),
        (lambda p, a: p["every_call_judged"].update(mutant="m"), "only a property of a table has a kernel mutant"),
        (lambda p, a: p["every_call_judged"].update(level="galaxy"), "level 'galaxy'"),
        (lambda p, a: a["kernel_ceiling"].update(level="hoped"), "level 'hoped'"),
        (
            lambda p, a: a.update(unused={"level": "assumed", "statement": "s", "where": "w"}),
            "assumption unused is made by no property",
        ),
        (lambda p, a: a["kernel_ceiling"].pop("where"), "needs a statement and the place"),
    ],
)
def test_a_broken_map_is_reported(monkeypatch, edit, message) -> None:
    import copy

    data = copy.deepcopy(catalog.mas_map())
    edit(data["properties"], data["assumptions"])
    monkeypatch.setattr(catalog, "mas_map", lambda: data)
    assert any(message in line for line in catalog.map_problems()), catalog.map_problems()


def test_guaranteed_only_when_every_plugin_on_the_path_certifies_what_it_needs() -> None:
    sp = _all_ok("system_plugin")
    rows = verify.mas_properties(_agent(_plugin("system_plugin", sp)))
    row = _state(rows, "every_call_judged")
    assert row["state"] == "guaranteed" and row["path"] == ["system_plugin p"]
    assert row["assumes"] == [{"id": "kernel_judges_every_call", "level": "tested"}]
    # a second plugin on the path that fails one of the invariants: the property is violated, naming it
    bad = {**sp, "SP-09": "fail"}
    rows = verify.mas_properties(_agent(_plugin("system_plugin", sp), _plugin("system_plugin", bad, name="q")))
    row = _state(rows, "every_call_judged")
    assert row["state"] == "violated" and "system_plugin q: SP-09 fails" in row["why"]


@pytest.mark.parametrize("verdict", ["skip", "missing"])
def test_a_skipped_or_missing_verdict_is_not_a_guarantee(verdict) -> None:
    sp = _all_ok("system_plugin")
    sp["SP-08"] = verdict
    row = _state(verify.mas_properties(_agent(_plugin("system_plugin", sp))), "every_call_judged")
    assert row["state"] == "not_checked" and "SP-08" in row["why"]


def test_a_plugin_without_a_valid_certificate_guarantees_nothing_on_its_path() -> None:
    stale = {"kind": "system_plugin", "name": "s", "ref": None, "state": "stale", "why": "it changed: run --run"}
    row = _state(verify.mas_properties(_agent(stale)), "every_call_judged")
    assert row["state"] == "not_checked" and "system_plugin s: it changed" in row["why"]


def test_an_invariant_outside_a_plugins_contract_is_not_asked_of_it() -> None:
    sp = _all_ok("system_plugin")
    sp.pop("SP-09")
    row = _state(verify.mas_properties(_agent(_plugin("system_plugin", sp, outside=["SP-09"]))), "every_call_judged")
    assert row["state"] == "guaranteed"


def test_no_plugin_on_the_path_claims_nothing() -> None:
    row = _state(verify.mas_properties(_agent(_plugin("scheduler", {}))), "every_call_judged")
    assert row["state"] == "off_path" and row["path"] == []


def test_a_machine_of_the_agent_is_on_the_path_of_a_property_of_a_table() -> None:
    mc = _all_ok("machine_conformance")
    rows = verify.mas_properties(_agent(parts=(_part("activation", mc), _part("host_flow", {**mc, "MC-15": "fail"}))))
    row = _state(rows, "no_message_lost")
    assert row["state"] == "violated" and "machine host_flow: MC-15 fails" in row["why"]
    assert row["path"][:2] == ["machine activation", "machine host_flow"]


def test_a_property_of_the_whole_team_is_not_checked_unless_mas_ran_its_checks() -> None:
    row = _state(verify.mas_properties(_agent()), "delegated_budget_conserved")
    assert row["state"] == "not_checked" and "verify --mas" in row["why"] and row["whole_mas"] == ["WM-1"]
    assert {a["id"] for a in row["assumes"]} == {"transport_adds_no_message", "transport_delivers_what_it_took"}


def _report(agent: dict) -> dict:
    return {
        "agents": {
            "a": {**agent, "plugins": [], "spec_properties": [], "composition": {"classes": {}, "not_composing": []}}
        },
        "ok": True,
    }


def test_a_gap_is_always_named_and_a_guarantee_shows_what_it_rests_on_when_asked() -> None:
    rows = verify.mas_properties(_agent(_plugin("system_plugin", _all_ok("system_plugin"))))
    text = verify.render(_report({"mas_properties": rows}))
    assert "mas not checked" not in text  # off by default: a team property is named with --gaps
    gaps = verify.render(_report({"mas_properties": rows}), gaps=True)
    assert "mas not checked" in gaps and "delegated_budget_conserved" in gaps and "--mas" in gaps
    assert "every_call_judged" not in text  # a guarantee is not repeated by default
    loud = verify.render(_report({"mas_properties": rows}), verbose=True)
    assert "mas guaranteed" in loud and "rests on: kernel_judges_every_call (tested)" in loud
    broken = verify.mas_properties(_agent(_plugin("system_plugin", {**_all_ok("system_plugin"), "SP-08": "fail"})))
    assert "mas violated" in verify.render(_report({"mas_properties": broken}))


def test_a_guarantee_can_be_required_by_the_name_of_the_property() -> None:
    rows = verify.mas_properties(_agent(_plugin("system_plugin", _all_ok("system_plugin"))))
    agent = {"plugins": [], "spec_properties": [], "mas_properties": rows}
    got = verify.required(agent, ["mas.every_call_judged", "mas.delegated_budget_conserved", "mas.nope"])  # not run
    assert [r["state"] for r in got] == ["guaranteed", "not_guaranteed", "absent"]


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")


def test_verify_reads_the_map_from_the_real_certificates(tmp_path) -> None:
    folder = tmp_path / "plugin"
    folder.mkdir()
    (folder / "mine.py").write_text(GOOD)
    agents = {"a": {"spec": {"system_plugins": [{"type": "mine", "ref": f"{folder / 'mine.py'}:Mine"}]}}}
    before = verify.verify(agents)
    judged = _state(before["agents"]["a"]["mas_properties"], "every_call_judged")
    assert judged["state"] == "not_checked" and "no certificate" in judged["why"]
    ran = verify.verify(agents, run=True)
    assert _state(ran["agents"]["a"]["mas_properties"], "every_call_judged")["state"] == "guaranteed"
    assert verify.verify(agents, require=["mas.every_call_judged"])["ok"] is True
    assert verify.verify(agents, run=True, complete=True)["ok"] is False  # the gap and the open properties


def _local_edit(monkeypatch, edit) -> list[str]:
    import copy

    data = copy.deepcopy(catalog.mas_map())
    edit(data["local"])
    monkeypatch.setattr(catalog, "mas_map", lambda: data)
    return catalog.map_problems()


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda m: m["kinds"].pop("scheduler"), "SC-01"),
        (lambda m: m["kinds"]["scheduler"].update(count=1), "the default covers 1 invariants and 9 are left"),
        (lambda m: m["kinds"]["scheduler"].pop("reason"), "the default has no reason"),
        (lambda m: m["kinds"].update(nope={"count": 0, "reason": "r"}), "local nope: no such kind"),
        (lambda m: m["invariants"].setdefault("scheduler", {}).update({"SC-99": "r"}), "no invariant SC-99"),
        (lambda m: m["invariants"].setdefault("design_pattern", {}).update({"DP-10": "r"}), "a property names it"),
        (lambda m: m["invariants"]["identity_scheme"].update({"IS-52": ""}), "IS-52: no reason"),
    ],
)
def test_an_invariant_that_names_no_property_and_is_not_marked_local_is_reported(monkeypatch, edit, message) -> None:
    assert any(message in line for line in _local_edit(monkeypatch, edit))


def test_a_new_invariant_in_a_kit_is_not_marked_local_by_being_added(monkeypatch) -> None:
    real = catalog.invariants_of
    monkeypatch.setattr(
        catalog, "invariants_of", lambda kind: [*real(kind), "SC-77"] if kind == "scheduler" else real(kind)
    )
    problems = catalog.map_problems()
    assert any("scheduler" in p and "SC-77" in p and "marked local on purpose" in p for p in problems), problems
