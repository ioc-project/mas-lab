#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl verify --mas``: the checks of a whole team, each with the mutant of the reference team that breaks it.

A result is typed (proven, bounded, unproven, violated); a check that cannot run is a failure; the work is linear in the
agents and edges."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from mas.testkit import catalog, certify, verify, whole_mas
from mas.testkit.contracts import whole_mas as kit
from mas.testkit.contracts.whole_mas import LINK, MUTANTS, reference, swap, table
from mas.testkit.whole_mas import BOUNDED, PROVEN, UNPROVEN, VIOLATED

IDS = ("WM-1", "WM-2", "WM-3", "WM-4")


def _states(team: whole_mas.Team) -> dict[str, str]:
    return {r["id"]: r["state"] for r in whole_mas.report(team)["rows"]}


def test_the_reference_team_keeps_every_property_and_names_the_bound_it_was_walked_within() -> None:
    got = whole_mas.report(reference())
    assert got["ok"] is True and got["agents"] == 2 and got["edges"] == 1
    assert {r["id"]: r["state"] for r in got["rows"]} == dict.fromkeys(IDS, BOUNDED)
    assert all(r["bounds"] == {"budget": 3} for r in got["rows"])
    assert {r["property"] for r in got["rows"]} == set(whole_mas.PROPERTY.values())


@pytest.mark.parametrize("inv_id", IDS)
def test_each_mutant_breaks_its_own_property_and_only_that_one(inv_id) -> None:
    states = _states(MUTANTS[inv_id]())
    assert states.pop(inv_id) == VIOLATED
    assert set(states.values()) <= {BOUNDED, PROVEN}, states


def test_a_table_with_only_symbols_is_proven_not_bounded() -> None:
    team = reference(budget=table("phase"))  # both tables of the agents are the finite one
    team = replace(team, tables={a: [table("phase")] for a in team.tables})
    got = {r["id"]: r for r in whole_mas.report(team)["rows"]}
    assert got["WM-3"]["state"] == PROVEN and got["WM-3"]["bounds"] == {}


def test_the_kit_holds_on_the_checks_it_ships_and_each_invariant_turns_red_for_a_check_that_says_yes() -> None:
    assert {i: v for i, _s, v, _d in kit.run_invariants()} == dict.fromkeys(kit.INVARIANTS, "ok")

    class Yes:
        @staticmethod
        def check(inv_id, team):
            return {"state": PROVEN, "why": "yes", "bounds": {}}

    red = {i: v for i, _s, v, _d in kit.run_invariants(Yes())}
    assert red == dict.fromkeys(kit.INVARIANTS, "fail")  # also WM-5: a missing agent is not a proof


def test_an_unseen_agent_makes_every_check_unproven_never_a_skip() -> None:
    team = reference(edges={("planner", "researcher"): LINK, ("planner", "ghost"): LINK})
    got = whole_mas.report(team)
    assert {r["id"]: r["state"] for r in got["rows"]} == dict.fromkeys(IDS, UNPROVEN) and got["ok"] is False
    assert "ghost" in whole_mas.problems_of(got)[0]


def test_what_a_receipt_does_not_add_is_a_violation_of_wm1_on_the_receiving_side() -> None:
    team = reference(
        budget=table(
            "budget",
            swap(
                'set: {held: "held + slice", received: "received + slice"}',
                'set: {held: "held + slice", received: "received"}',
            ),
        )
    )
    got = {r["id"]: r for r in whole_mas.report(team)["rows"]}
    assert got["WM-1"]["state"] == VIOLATED and "taking" in got["WM-1"]["why"]


def test_a_spent_token_booked_as_handed_on_breaks_the_team_ledger_not_the_edge() -> None:
    mutant = swap(
        'spend: {where: "spent < bound"',
        'spend: {where: "spent < bound and handed < bound"',
    )
    book = swap('set: {held: "held - 1", spent: "spent + 1"}', 'set: {held: "held - 1", handed: "handed + 1"}')
    team = reference(budget=table("budget", lambda text: book(mutant(text))))
    got = {r["id"]: r for r in whole_mas.report(team)["rows"]}
    assert got["WM-1"]["state"] in (BOUNDED, PROVEN) and got["WM-2"]["state"] == VIOLATED
    assert "which only a send or a receipt may" in got["WM-2"]["why"]


def test_a_number_sent_to_an_agent_with_no_table_for_it_leaves_the_team() -> None:
    team = reference(extra={"auditor": []}, edges={("planner", "researcher"): LINK, ("planner", "auditor"): LINK})
    got = {r["id"]: r for r in whole_mas.report(team)["rows"]}
    assert got["WM-2"]["state"] == VIOLATED and "leaves the team" in got["WM-2"]["why"]


def test_order_is_held_by_an_ordered_link_or_a_sender_that_waits_and_lost_by_a_loose_link() -> None:
    loose = {("planner", "researcher"): {"link": "x", "ordered": False}}
    assert _states(reference(edges=loose, waits={}))["WM-3"] == VIOLATED
    assert _states(reference(edges=loose, waits={"planner": {"researcher"}}))["WM-3"] == BOUNDED
    unknown = {("planner", "researcher"): {"link": "x", "ordered": None}}
    assert _states(reference(edges=unknown, waits={}))["WM-3"] == UNPROVEN


def test_two_senders_race_even_over_ordered_links_and_a_table_that_commutes_does_not_care() -> None:
    race = MUTANTS["WM-3"]()
    assert "they race" in whole_mas.cross_agent_order(race)["why"]
    budget = table("budget")  # a receipt adds to what is held: the order of two grants changes nothing
    team = replace(
        race,
        tables={"planner": [budget], "researcher": [budget], "reviewer": [budget]},
    )
    assert whole_mas.cross_agent_order(team)["state"] == BOUNDED


def test_a_ring_of_grants_is_a_deadlock_a_ring_of_waits_is_one_and_a_chain_is_neither() -> None:
    assert (
        "agents wait for each other: planner -> researcher -> planner"
        in whole_mas.no_team_deadlock(MUTANTS["WM-4"]())["why"]
    )
    unfunded = table(
        "budget", swap('fund: {where: "held + total <= bound and funded + total <= bound"', 'fund: {where: "False"')
    )
    ring = {("planner", "researcher"): LINK, ("researcher", "planner"): LINK}
    got = whole_mas.no_team_deadlock(reference(budget=unfunded, waits={}, edges=ring))
    assert got["state"] == VIOLATED and "each need a grant" in got["why"]
    chain = whole_mas.no_team_deadlock(reference(waits={"planner": {"researcher"}}))
    assert chain["state"] == BOUNDED
    funded_ring = whole_mas.no_team_deadlock(reference(waits={}, edges=ring))
    assert funded_ring["state"] == BOUNDED  # both can send on their own funding: no one waits for a grant


def test_a_table_the_kit_cannot_walk_is_unproven_not_skipped() -> None:
    broken = table("budget", swap('spend: {where: "spent < bound"', 'spend: {where: "True"'))
    got = whole_mas.report(reference(budget=broken))
    assert got["ok"] is False and {r["state"] for r in got["rows"]} >= {UNPROVEN}
    assert "cannot be walked" in whole_mas.problems_of(got)[0]


def test_the_work_is_linear_in_the_agents_and_the_tables_are_walked_once_per_table() -> None:
    def ring_of(n: int) -> whole_mas.Team:
        budget, phase = table("budget"), table("phase")
        names = [f"a{i}" for i in range(n)]
        edges = {(a, b): LINK for a, b in zip(names, names[1:], strict=False)}
        return whole_mas.Team({a: [budget, phase] for a in names}, {a: set() for a in names}, edges, frozenset(names))

    walks = []
    real = whole_mas._Table.__init__

    def counting(self, machine):
        walks.append(machine.name)
        real(self, machine)

    import unittest.mock as mock

    with mock.patch.object(whole_mas._Table, "__init__", counting):
        t0 = time.perf_counter()
        small = whole_mas.report(ring_of(20))
        mid = time.perf_counter()
        big = whole_mas.report(ring_of(200))
        end = time.perf_counter()
    assert small["ok"] and big["ok"]
    assert sorted(set(walks)) == ["budget", "phase"] and len(walks) == 4  # one walk per distinct table, per report
    assert end - mid < max(0.5, 40 * (mid - t0)), "ten times the agents took far more than ten times as long"


def test_the_catalogue_row_of_each_check_names_its_kit_invariant_and_its_mutant() -> None:
    assert catalog.map_problems() == []
    rows = catalog.mas_properties()
    for inv_id, pid in whole_mas.PROPERTY.items():
        assert rows[pid]["whole_mas"] == [inv_id] and inv_id in MUTANTS and "gap" not in rows[pid]


# ---- through verify -------------------------------------------------------------------------------------------------

BUDGET = (Path(kit.TABLES) / "budget.machine.yaml").read_text()


def test_the_kit_copy_of_the_budget_table_is_the_one_the_docs_show() -> None:
    docs = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml"
    assert not docs.exists() or docs.read_text() == BUDGET


def _agent(tmp_path, monkeypatch, module: str, text: str) -> dict:
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / f"{module}.py").write_text("class Plugin: ...\n")
    (tmp_path / f"{module}.machine.yaml").write_text(text)
    return {"spec": {"design_pattern": "react", "communication": {"receive_api": {"ref": f"{module}:Plugin"}}}}


def _team(tmp_path, monkeypatch, *, planner_peers=("researcher",), researcher_peers=()) -> dict:
    agents = {
        "planner": _agent(tmp_path, monkeypatch, "wm_planner_budget", BUDGET),
        "researcher": _agent(tmp_path, monkeypatch, "wm_researcher_budget", BUDGET),
    }
    agents["planner"]["spec"]["communication"]["peers"] = list(planner_peers)
    agents["researcher"]["spec"]["communication"]["peers"] = list(researcher_peers)
    return agents


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")


def test_verify_checks_the_whole_team_only_when_asked_and_says_so(tmp_path, monkeypatch) -> None:
    agents = _team(tmp_path, monkeypatch)
    off = verify.verify(agents)
    assert "whole_mas" not in off
    row = {r["id"]: r for r in off["agents"]["planner"]["mas_properties"]}["delegated_budget_conserved"]
    assert row["state"] == "not_checked" and "--mas" in row["why"]
    on = verify.verify(agents, mas=True)
    assert on["ok"] is True and [r["state"] for r in on["whole_mas"]["rows"]] == [BOUNDED] * 4
    row = {r["id"]: r for r in on["agents"]["planner"]["mas_properties"]}["delegated_budget_conserved"]
    assert row["state"] == "bounded" and row["bounds"] == {"budget": 3} and row["checked"] == BOUNDED
    text = verify.render(on)
    assert "whole MAS (2 agent(s), 1 edge(s))" in text and "WM-1 bounded" in text and "within {'budget': 3}" in text
    assert verify.verify(agents, mas=True, require=["mas.delegated_budget_conserved"])["ok"] is True
    assert verify.verify(agents, mas=True, complete=True)["agents"]["planner"]["mas_properties"]


def test_a_ring_between_the_agents_fails_verify_with_the_ring_named(tmp_path, monkeypatch) -> None:
    agents = _team(tmp_path, monkeypatch, researcher_peers=("planner",))
    report = verify.verify(agents, mas=True)
    assert report["ok"] is False
    rows = {r["id"]: r for r in report["whole_mas"]["rows"]}
    assert rows["WM-4"]["state"] == VIOLATED and "planner -> researcher -> planner" in rows["WM-4"]["why"]
    text = verify.render(report)
    assert "WM-4 violated" in text and text.rstrip().endswith("not verified")
    assert {r["id"]: r for r in report["agents"]["planner"]["mas_properties"]}["no_team_deadlock"][
        "state"
    ] == "violated"


def test_a_peer_that_is_not_in_the_team_fails_verify_and_the_run_adds_the_kit(tmp_path, monkeypatch) -> None:
    agents = _team(tmp_path, monkeypatch, planner_peers=("researcher", "ghost"))
    report = verify.verify(agents, mas=True)
    assert report["ok"] is False and {r["state"] for r in report["whole_mas"]["rows"]} == {UNPROVEN}
    assert [r["state"] for r in report["whole_mas"]["kit"]] == ["not_checked"] * 5
    team = _team(tmp_path, monkeypatch)
    specs = {a: item["spec"] for a, item in team.items()}
    plugins = {a: {"plugins": verify.plugins_of(spec)} for a, spec in specs.items()}
    ran = verify.whole_report(plugins, specs, {}, run=True)
    assert [r["state"] for r in ran["kit"]] == ["ok"] * 5 and ran["ok"] is True
    assert "whole MAS kit: WM-1 ok" in "\n".join(whole_mas.render_lines(ran, verbose=False))


def test_a_team_that_carries_nothing_has_nothing_to_conserve_and_is_proven(tmp_path, monkeypatch) -> None:
    plain = BUDGET.replace(
        "carries:\n  slice: {type: nat, max: 1000, on_send: delegate, from: sent, on_receive: granted}\n", ""
    )
    assert plain != BUDGET
    solo = {"solo": _agent(tmp_path, monkeypatch, "wm_solo_budget", plain)}
    report = verify.verify(solo, mas=True)
    rows = {r["id"]: r for r in report["whole_mas"]["rows"]}
    assert report["whole_mas"]["ok"] is True and {r["state"] for r in rows.values()} == {PROVEN}
    assert "nothing" in rows["WM-1"]["why"] or "no table" in rows["WM-1"]["why"]
