#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""`verify` at team level: per edge and per property, what makes carried state safe across agents.

Each case is one edge of a planner -> researcher team whose tables carry a budget slice; the edge declares its link and
its signing in `communication.peers`. A failing edge is a failure of the whole team, a check that cannot run is a
failure, and every verdict names the property (CS-2, CS-4, CS-6, CS-7)."""

from __future__ import annotations

from pathlib import Path

from mas.testkit import transport, verify
from mas.testkit.mocks.carried_signing import HmacKeyStore

BUDGET = (Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml").read_text()
CARRY = "slice: {type: nat, max: 1000, on_send: delegate, from: sent, on_receive: granted}"
NO_CONSERVATION = "".join(line + "\n" for line in BUDGET.splitlines() if "nothing_is_created_or_lost" not in line)
A2A = {"type": "a2a", "params": {"carried_state": True}}


def _agent(tmp_path, monkeypatch, module: str, text: str) -> dict:
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / f"{module}.py").write_text("class Plugin: ...\n")
    (tmp_path / f"{module}.machine.yaml").write_text(text)
    plugin = {"kind": "budget_scheme", "name": module, "ref": f"{module}:Plugin", "state": "certified"}
    return {"plugins": [plugin]}


def _team(tmp_path, monkeypatch, *, peer=None, receiver: str = BUDGET, link=None):
    """``peer`` is what the planner's ``communication.peers`` says of the researcher. The module names are unique to the
    test: a module of the same name another test already imported would be found in ``sys.modules`` instead."""
    unique = "".join(c if c.isalnum() else "_" for c in tmp_path.name)
    agents = {
        "planner": _agent(tmp_path, monkeypatch, f"planner_budget_{unique}", BUDGET),
        "researcher": _agent(tmp_path, monkeypatch, f"researcher_budget_{unique}", receiver),
    }
    specs = {"planner": {"communication": {"peers": [peer or "researcher"]}}, "researcher": {}}
    return agents, specs, ({"planner": link} if link else {})


def _verdicts(agents, specs, links, *, run=False) -> dict[str, str]:
    report = verify.carried_report(agents, specs, links, run=run)
    assert len(report["edges"]) == 1
    return {r["id"]: r["state"] for r in report["edges"][0]["checks"]}


def test_an_edge_declares_its_link_and_signing_where_the_team_declares_the_edge() -> None:
    spec = {
        "communication": {
            "peers": [
                "plain",
                {"id": "wired", "link": A2A, "signing": {"required": True, "key": "k"}},
                {"id": "off", "enabled": False},
                {"id": "odd", "signing": "yes"},
                {"nope": 1},
            ]
        }
    }
    edges = transport.edges_of(spec)
    assert edges["plain"] == {"enabled": True, "link": None, "signing": None}
    assert edges["wired"]["link"] == A2A and edges["wired"]["signing"] == {"required": True, "key": "k"}
    assert edges["off"]["enabled"] is False and edges["odd"]["signing"] is None and len(edges) == 4
    assert transport.edges_of({}) == {}


def test_an_in_process_edge_is_a_trusted_channel_and_passes_every_property(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch)
    assert _verdicts(agents, specs, links) == {"CS-2": "ok", "CS-4": "ok", "CS-6": "ok", "CS-7": "ok"}
    assert verify.carried_problems(agents, specs, links) == []


def test_a_wire_link_that_does_not_say_it_carries_state_fails_cs2(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch, peer={"id": "researcher", "link": "a2a"})
    got = _verdicts(agents, specs, links)
    assert got["CS-2"] == "fail"
    assert any("does not claim `carries`" in p for p in verify.carried_problems(agents, specs, links))


def test_an_unsigned_wire_edge_fails_cs4_unless_the_receiver_treats_the_field_as_unverified(
    tmp_path, monkeypatch
) -> None:
    peer = {"id": "researcher", "link": A2A}
    agents, specs, links = _team(tmp_path, monkeypatch, peer=peer)
    assert _verdicts(agents, specs, links)["CS-4"] == "fail"
    soft = BUDGET.replace(CARRY, CARRY[:-1] + ", unverified: true}")
    agents, specs, links = _team(tmp_path, monkeypatch, peer=peer, receiver=soft)
    assert _verdicts(agents, specs, links)["CS-4"] == "ok"


def test_a_signed_wire_edge_needs_a_key_to_be_named(tmp_path, monkeypatch) -> None:
    for signing, want in (
        ({"required": True, "key": "planner-signing"}, "ok"),
        ({"required": True}, "fail"),
        ({"required": False, "key": "k"}, "fail"),
    ):
        peer = {"id": "researcher", "link": A2A, "signing": signing}
        agents, specs, links = _team(tmp_path, monkeypatch, peer=peer)
        assert _verdicts(agents, specs, links)["CS-4"] == want, signing


def test_a_receiver_that_owns_no_such_name_fails_cs6_and_one_without_conservation_fails_cs7(
    tmp_path, monkeypatch
) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch, receiver=NO_CONSERVATION)
    got = _verdicts(agents, specs, links)
    assert got["CS-7"] == "fail" and got["CS-6"] == "ok"
    other = BUDGET.replace("name: budget", "name: other")
    agents, specs, links = _team(tmp_path, monkeypatch, receiver=other)
    assert _verdicts(agents, specs, links)["CS-6"] == "fail"


def test_an_unknown_link_and_a_missing_agent_fail_and_are_never_skipped(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch, peer={"id": "researcher", "link": "nonesuch"})
    got = _verdicts(agents, specs, links)
    assert got["CS-2"] == "fail" and got["CS-4"] == "fail"
    agents, specs, links = _team(tmp_path, monkeypatch)
    del agents["researcher"]
    got = _verdicts(agents, specs, links)
    assert got["CS-6"] == "fail" and got["CS-7"] == "fail" and got["CS-4"] == "not_checked"
    assert any("was not given" in p for p in verify.carried_problems(agents, specs, links))


def test_the_default_link_of_an_agent_still_comes_from_links(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch, link="nonesuch")
    assert _verdicts(agents, specs, links)["CS-2"] == "fail"


def test_the_contract_is_proved_on_the_halves_the_runtime_ships_only_when_asked_to_run(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch)
    skipped = verify.carried_report(agents, specs, links, run=False)["contract"]
    assert [r["id"] for r in skipped] == [f"CS-{n}" for n in range(1, 10)] and {r["state"] for r in skipped} == {
        "not_checked"
    }
    proved = verify.carried_report(agents, specs, links, run=True)["contract"]
    assert {r["state"] for r in proved} == {"ok"}


def test_a_team_with_no_carried_state_has_nothing_to_report() -> None:
    report = verify.carried_report({"a": {"plugins": []}}, {"a": {}}, {})
    assert report == {"edges": [], "contract": [], "limits": []}
    assert transport.render_lines(report, verbose=True) == []


def test_the_report_shows_each_edge_with_its_verdicts_and_the_limits_in_verbose(tmp_path, monkeypatch) -> None:
    agents, specs, links = _team(tmp_path, monkeypatch, peer={"id": "researcher", "link": "a2a"})
    report = {"agents": {}, "ok": False, "transport": verify.carried_report(agents, specs, links, run=True)}
    report["carried"] = transport.problems_of(report["transport"])
    brief = verify.render(report)
    assert "transport planner -> researcher (a2a, leaves the process): budget.slice:" in brief
    assert "CS-2 fail" in brief and "carried state problem: edge planner -> researcher: CS-2" in brief
    assert "transport limits" not in brief
    full = verify.render(report, verbose=True)
    assert "transport limits" in full and "key reference" in full and "transport contract:" in full


def test_verify_carries_the_transport_report_and_fails_on_a_failed_edge(monkeypatch) -> None:
    assert verify.verify({"a": {"spec": {}}})["transport"] == {"edges": [], "contract": [], "limits": []}
    failing = {"edges": [{"edge": "a -> b", "link": "x", "trusted": None, "names": [], "checks": []}], "contract": []}
    failing["edges"][0]["checks"] = [{"id": "CS-2", "state": "fail", "why": "no"}]
    monkeypatch.setattr(verify, "carried_report", lambda *a, **k: {**failing, "limits": []})
    out = verify.verify({"a": {"spec": {}}})
    assert out["ok"] is False and out["carried"] == ["edge a -> b: CS-2 no"]


def test_given_a_key_store_the_key_an_edge_names_must_resolve_in_it(tmp_path, monkeypatch) -> None:
    peer = {"id": "researcher", "link": A2A, "signing": {"required": True, "key": "planner-signing"}}
    agents, specs, links = _team(tmp_path, monkeypatch, peer=peer)
    held = HmacKeyStore({"planner-signing": ("k1", b"key")})
    report = verify.carried_report(agents, specs, links, keys=held)
    (cs4,) = [r for r in report["edges"][0]["checks"] if r["id"] == "CS-4"]
    assert cs4["state"] == "ok" and "held by the key store" in cs4["why"]
    assert not any("key store" in why for why in report["limits"])  # the limit is lifted: the key was resolved
    empty = verify.carried_report(agents, specs, links, keys=HmacKeyStore({}))
    (cs4,) = [r for r in empty["edges"][0]["checks"] if r["id"] == "CS-4"]
    assert cs4["state"] == "fail" and "`planner-signing` cannot be resolved" in cs4["why"]


def test_without_a_key_store_the_key_is_only_checked_to_be_named_and_the_limit_is_listed(tmp_path, monkeypatch) -> None:
    peer = {"id": "researcher", "link": A2A, "signing": {"required": True, "key": "planner-signing"}}
    agents, specs, links = _team(tmp_path, monkeypatch, peer=peer)
    report = verify.carried_report(agents, specs, links)
    assert any("key store" in why for why in report["limits"])
    (cs4,) = [r for r in report["edges"][0]["checks"] if r["id"] == "CS-4"]
    assert cs4["state"] == "ok" and "held by" not in cs4["why"]
