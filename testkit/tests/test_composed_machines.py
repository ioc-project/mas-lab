#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The properties of the machines of an agent hold on the machines run together, and a machine the runtime cannot run
without is named as core: a property of a table is guaranteed only if it holds on the composition."""

from __future__ import annotations

import dataclasses

import pytest
from mas.runtime.machines.coupling import load_coupling
from mas.runtime.machines.spec import check_properties
from mas.testkit import catalog, certify, verify
from mas.testkit.machines import compose

HOST = load_coupling("host")


def _rows(coupling=HOST):
    groups = compose.composed(coupling, coupling.tables(), catalog.stop_properties())
    return {k: v for g in groups for k, v in g["properties"].items()}


def test_every_property_of_every_machine_holds_on_the_machines_run_together() -> None:
    groups = compose.composed(HOST, HOST.tables(), catalog.stop_properties())
    assert all(g["complete"] for g in groups)
    big = next(g for g in groups if "dp_scheduler" in g["machines"])
    assert big["machines"] == ["timer_inbox", "host_flow", "activation", "dp_scheduler"]
    assert big["states"] > 500  # the product, not each machine alone
    assert {k for k, v in _rows().items() if v != "holds"} == set()


def test_machines_with_no_link_between_them_are_walked_on_their_own() -> None:
    names = [g["machines"] for g in compose.composed(HOST, HOST.tables())]
    assert ["dp_batch"] in names and ["wallet"] in names and ["children"] in names


def test_a_machine_that_keeps_its_property_alone_is_caught_when_the_wiring_never_ends_its_turn() -> None:
    """The host flow keeps its property alone (an input ends the turn); with the scheduler's answer and error wired to
    nothing, no turn of the whole ever ends, and the host flow fails the same property on the composition."""
    loose = dataclasses.replace(
        HOST,
        links=tuple(link for link in HOST.links if not (link[0][0] == "dp_scheduler" and link[1][0] == "host_flow")),
    )
    rows = _rows(loose)
    assert rows["host_flow.a_turn_can_end"].startswith("fails")
    assert _rows()["host_flow.a_turn_can_end"] == "holds"
    assert HOST.tables()["host_flow"].problems() == [] and check_properties(HOST.tables()["host_flow"]) == []


def test_a_turn_that_ends_without_an_answer_ends_the_turn_and_a_missing_link_for_it_is_not_hidden() -> None:
    """The scheduler's ``turn_over`` (a context blocked or ended, a stale return, a pause or an abort that cut a turn
    short) ends the turn in the coupling, as on the real host. Without that link the turn is never ended, and no input
    the outside may give hides it."""
    assert (("dp_scheduler", "turn_over"), ("host_flow", "end")) in HOST.links
    assert (("dp_scheduler", "turn_over"), ("activation", "finish")) in HOST.links
    loose = dataclasses.replace(
        HOST, links=tuple(link for link in HOST.links if link[0] != ("dp_scheduler", "turn_over"))
    )
    rows = _rows(loose)
    assert rows["host_flow.a_turn_can_end"].startswith("fails")
    assert rows["activation.a_turn_can_end"].startswith("fails")


def test_the_environment_is_limited_to_what_the_host_can_be_asked() -> None:
    from mas.runtime.machines.coupling import Coupling

    assert isinstance(HOST, Coupling)
    assert "dp_scheduler.steer" not in HOST.environment  # an idle steer is a host message
    free = dataclasses.replace(HOST, environment={})
    big = lambda c: next(  # noqa: E731
        g for g in compose.composed(c, c.tables(), catalog.stop_properties()) if "dp_scheduler" in g["machines"]
    )
    assert big(free)["states"] > big(HOST)["states"]  # the rules keep out what the host cannot be asked
    assert big(HOST)["states"] < 10_000  # and the walk stays small


def test_with_the_inputs_that_stop_the_run_fed_a_stopped_run_is_reached_and_final() -> None:
    wanted = {
        "dp_scheduler.the_run_can_be_stopped",
        "dp_scheduler.a_stopped_run_stays_stopped",
        "dp_scheduler.nothing_is_sent_after_stop",
    }
    assert catalog.stop_properties() == wanted
    rows = _rows()
    assert {rows[k] for k in wanted} == {"holds"}
    group = next(g for g in compose.composed(HOST, HOST.tables(), frozenset(wanted)) if "dp_scheduler" in g["machines"])
    assert group["states_with_stops"] > group["states"]  # the second walk is the one with the stops


def test_a_walk_that_does_not_finish_claims_nothing(monkeypatch) -> None:
    monkeypatch.setattr(compose, "CAP", 50)
    groups = compose.composed(HOST, HOST.tables())
    big = next(g for g in groups if "dp_scheduler" in g["machines"])
    assert big["complete"] is False
    assert {v.split(":")[0] for v in big["properties"].values()} == {"not_checked"}


def test_the_inputs_that_stop_the_run_are_not_fed_to_a_group_of_linked_machines() -> None:
    assert compose.STOPS_THE_RUN == {"abort", "hitl_terminate", "ctx_ended"}


def _agent(*, composed: list[dict]) -> dict:
    return {"plugins": [], "machines": {"parts": [], "composed": composed}}


def _group(verdict: str) -> dict:
    wanted = catalog.mas_properties()["turn_ends"]["machine_properties"]
    return {
        "machines": ["host_flow", "activation"],
        "states": 3,
        "complete": True,
        "properties": {
            item: verdict if item == "host_flow.a_turn_can_end" else "holds"
            for item in wanted
            if item.split(".")[0] in ("host_flow", "activation")
        },
    }


def _turn_ends(rows: list[dict]) -> dict:
    return next(r for r in rows if r["id"] == "turn_ends")


def test_a_property_of_a_table_that_fails_on_the_composition_is_violated() -> None:
    row = _turn_ends(verify.mas_properties(_agent(composed=[_group("fails: from a state")])))
    assert row["state"] == "violated"
    assert "composition of host_flow, activation: host_flow.a_turn_can_end fails" in row["why"]
    assert row["composed"]["host_flow.a_turn_can_end"].startswith("fails")


def test_a_composition_that_was_not_walked_to_its_end_is_not_a_guarantee() -> None:
    row = _turn_ends(verify.mas_properties(_agent(composed=[_group("not_checked: the walk passed 50 states")])))
    assert row["state"] == "not_checked"


def test_a_composition_that_holds_is_on_the_path_of_the_property() -> None:
    row = _turn_ends(verify.mas_properties(_agent(composed=[_group("holds")])))
    assert "composition of host_flow, activation" in row["path"]
    assert row["composed"] == {"host_flow.a_turn_can_end": "holds", "activation.a_turn_can_end": "holds"}
    assert row["state"] == "guaranteed" or "no certificate" in row["why"]


def test_machines_the_agent_does_not_bring_are_not_on_the_path() -> None:
    row = _turn_ends(verify.mas_properties(_agent(composed=[])))
    assert row["state"] == "off_path" and "composed" not in row


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda p: p["turn_ends"].update(machine_properties=["host_flow.nope"]), "host_flow.nope is not a property"),
        (lambda p: p["turn_ends"].pop("machine_properties"), "names the machine_properties that carry it"),
        (
            lambda p: p["every_call_judged"].update(machine_properties=["host_flow.a_turn_can_end"]),
            "only a property of a table names machine_properties",
        ),
    ],
)
def test_the_properties_a_table_carries_are_checked_against_the_specs(monkeypatch, edit, message) -> None:
    import copy

    data = copy.deepcopy(catalog.mas_map())
    edit(data["properties"])
    monkeypatch.setattr(catalog, "mas_map", lambda: data)
    assert any(message in line for line in catalog.map_problems()), catalog.map_problems()


# --- the core machines ---------------------------------------------------------------------------------------------


def test_the_machines_the_runtime_cannot_run_without_are_the_core_ones() -> None:
    assert set(catalog.core_machines()) == {"activation", "host_flow", "timer_inbox", "dp_scheduler"}
    assert catalog.problems() == []


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda m: m["wallet"].update(core="yes"), "wallet: core must be true or false"),
        (lambda m: m["wallet"].pop("why"), "wallet: no reason for core"),
        (lambda m: m.pop("wallet"), "wallet: no core flag"),
        (lambda m: m.update(ghost={"core": True, "why": "w"}), "ghost: not one of the machines the kit covers"),
    ],
)
def test_a_broken_core_flag_is_reported(monkeypatch, edit, message) -> None:
    import copy

    spec = copy.deepcopy(catalog.load())
    edit(spec["kinds"]["machine_conformance"]["machines"])
    monkeypatch.setattr(catalog, "load", lambda: spec)
    assert any(message in line for line in catalog._machine_problems())


@pytest.fixture
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")


def test_a_missing_core_machine_is_listed_and_fails_only_when_the_spec_asks(_store) -> None:
    agents = {"a": {"spec": {}}}  # no receive API and no design pattern: no core machine
    default = verify.verify(agents)
    assert set(default["agents"]["a"]["machines"]["core_missing"]) == set(catalog.core_machines())
    assert default["ok"] is True  # off by default
    assert "core machine missing" not in verify.render(default)
    asked = verify.verify(agents, core_machines=True)
    assert asked["ok"] is False
    assert "core machine missing: activation" in verify.render(asked)


def test_an_agent_that_brings_every_core_machine_passes_when_the_spec_asks(_store) -> None:
    agents = {"a": {"spec": {"design_pattern": "react", "communication": {"receive_api": {"type": "queue"}}}}}
    got = verify.verify(agents, core_machines=True)["agents"]["a"]["machines"]
    assert got["core_missing"] == {}


def test_a_route_to_a_machine_that_is_not_here_leaves_the_input_to_its_own_machine() -> None:
    """A scheduler walked without the host flow (an agent with no receive API) is fed its steer itself: the route to
    ``host_flow.msg`` has nowhere to go."""
    scheduler = {"dp_scheduler": HOST.tables()["dp_scheduler"]}
    [group] = compose.composed(HOST, scheduler, frozenset())
    assert group["machines"] == ["dp_scheduler"] and group["complete"] is True
