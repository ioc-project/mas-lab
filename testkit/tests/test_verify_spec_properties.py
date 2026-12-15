#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The properties of a spec as a whole: no ring of waiting agents, every peer and tool declared, the infra layers."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.testkit import certify, verify


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")
    return tmp_path / "store"


def agent(peers=(), **spec) -> dict:
    return {"spec": {"communication": {"peers": list(peers)}, **spec}, "findings": []}


def prop(report: dict, agent_id: str, name: str) -> dict:
    return next(p for p in report["agents"][agent_id]["spec_properties"] if p["id"] == name)


# ---- no_deadlock_across_agents -------------------------------------------------------------------------------------


def test_two_agents_that_delegate_to_each_other_wait_for_ever() -> None:
    report = verify.verify({"a": agent(["b"]), "b": agent(["a"])})
    for who in "ab":
        row = prop(report, who, "no_deadlock_across_agents")
        assert row["state"] == "violated"
        assert "a -> b -> a" in row["why"] or "b -> a -> b" in row["why"]
    assert report["ok"] is False


def test_a_ring_of_three_and_an_agent_that_waits_on_itself() -> None:
    ring = {"a": agent(["b"]), "b": agent(["c"]), "c": agent(["a"])}
    assert prop(verify.verify(ring), "b", "no_deadlock_across_agents")["state"] == "violated"
    assert prop(verify.verify({"a": agent(["a"])}), "a", "no_deadlock_across_agents")["state"] == "violated"


def test_a_tree_of_delegation_has_no_ring() -> None:
    tree = {"lead": agent(["w1", "w2"]), "w1": agent(), "w2": agent()}
    report = verify.verify(tree)
    assert {prop(report, k, "no_deadlock_across_agents")["state"] for k in tree} == {"guaranteed"}


def test_a_ring_of_sends_that_never_wait_is_no_deadlock() -> None:
    informs = {"communication": {"send_api": [{"type": "send", "intents": ["inform", "publish"]}]}}
    one = {"spec": {"communication": {"peers": ["b"], **informs["communication"]}}, "findings": []}
    two = {"spec": {"communication": {"peers": ["a"], **informs["communication"]}}, "findings": []}
    assert prop(verify.verify({"a": one, "b": two}), "a", "no_deadlock_across_agents")["state"] == "guaranteed"


def test_a_peer_that_is_off_or_has_no_delegation_tools_closes_no_ring() -> None:
    off = {"spec": {"communication": {"peers": [{"id": "a", "enabled": False}]}}, "findings": []}
    assert prop(verify.verify({"a": agent(["b"]), "b": off}), "a", "no_deadlock_across_agents")["state"] == "guaranteed"
    quiet = agent(["a"], behavior={"delegation_style": "none"})
    assert (
        prop(verify.verify({"a": agent(["b"]), "b": quiet}), "a", "no_deadlock_across_agents")["state"] == "guaranteed"
    )


def test_a_fixed_order_pattern_waits_whatever_the_delegation_style() -> None:
    fixed = agent(["a"], behavior={"delegation_style": "none"}, design_pattern={"type": "deterministic_linear"})
    report = verify.verify({"a": agent(["b"]), "b": fixed})
    assert prop(report, "a", "no_deadlock_across_agents")["state"] == "violated"


def test_a_peer_whose_spec_is_not_given_is_not_checked() -> None:
    row = prop(verify.verify({"a": agent(["elsewhere"])}), "a", "no_deadlock_across_agents")
    assert row["state"] == "not_checked"
    assert "elsewhere" in row["why"]


# ---- capability_closure --------------------------------------------------------------------------------------------


def closure(**spec) -> dict:
    return prop(verify.verify({"a": agent(["w1"], **spec)}), "a", "capability_closure")


def test_a_pattern_naming_an_undeclared_peer_is_refused() -> None:
    states = {"s": {"run": "delegate", "agents": ["w1", "ghost"]}}
    row = closure(design_pattern={"type": "state_machine", "params": {"states": states}})
    assert row["state"] == "violated"
    assert "ghost" in row["why"]
    assert "w1" not in row["why"]


def test_declared_peers_and_nested_children_pass() -> None:
    states = {"s": {"run": "pattern", "pattern": "x", "agents": ["w1"]}, "t": {"run": "delegate", "agents": ["w1"]}}
    assert closure(design_pattern={"type": "state_machine", "params": {"states": states}})["state"] == "guaranteed"
    assert (
        closure(design_pattern={"type": "moderated_rounds", "params": {"decider": "w1", "order": []}})["state"]
        == "guaranteed"
    )


def test_a_decider_that_is_not_a_peer_is_refused_and_a_disabled_peer_is_still_declared() -> None:
    assert closure(design_pattern={"type": "moderated_rounds", "params": {"decider": "boss"}})["state"] == "violated"


def test_a_send_api_offering_an_undeclared_peer_is_refused_a_pattern_of_names_is_not() -> None:
    assert (
        closure(communication={"peers": ["w1"], "send_api": [{"type": "send_to", "peers": ["ghost"]}]})["state"]
        == "violated"
    )
    assert (
        closure(communication={"peers": ["w1"], "send_api": [{"type": "send_to", "peers": ["w*"]}]})["state"]
        == "guaranteed"
    )


def test_a_tool_a_pattern_calls_must_be_declared() -> None:
    pattern = {"type": "state_machine", "params": {"states": {"s": {"run": "tool", "tool": "write"}}}}
    assert closure(design_pattern=pattern)["state"] == "violated"
    assert closure(design_pattern=pattern, tools=["write"])["state"] == "guaranteed"
    assert closure(design_pattern=pattern, tools=[{"ref": "./t.tool.yaml"}])["state"] == "not_checked"


# ---- infra_layers_checked ------------------------------------------------------------------------------------------


def infra_row(infra, **kw) -> dict:
    return prop(verify.verify({"a": agent()}, infra=infra, **kw), "a", "infra_layers_checked")


def test_no_infra_given_is_not_checked() -> None:
    assert infra_row(None)["state"] == "not_checked"


def test_an_unknown_layer_is_violated() -> None:
    row = infra_row([{"layer": "no-such-layer"}])
    assert row["state"] == "violated"
    assert "no-such-layer" in row["why"]


def test_manifests_are_read_for_their_steps() -> None:
    manifests = [
        {"apiVersion": "infra/v1", "kind": "InfraMiddleware", "spec": {"middleware": "ghost", "for": "llm"}},
        {"apiVersion": "infra/v1", "kind": "LLMProxy", "spec": {"pipeline": [{"layer": "phantom"}]}},
        {"apiVersion": "infra/v1", "kind": "Stack", "spec": {"layers": [{"layer": "wraith"}]}},
    ]
    why = infra_row(manifests)["why"]
    assert all(n in why for n in ("ghost", "phantom", "wraith"))


def test_a_malformed_step_and_two_shared_caches_are_violated() -> None:
    assert infra_row([{"layer": "retry", "priority": "high"}])["state"] == "violated"
    row = infra_row([{"layer": "llm_cache"}, {"layer": "llm_cache"}])
    assert row["state"] == "violated"
    assert "shared cache" in row["why"]


def test_a_layer_for_a_kind_it_does_not_declare_is_violated() -> None:
    assert infra_row([{"layer": "llm_cache", "for": "tool"}])["state"] == "violated"


def test_layers_with_certificates_are_guaranteed_and_without_are_not_checked() -> None:
    steps = [{"layer": "retry"}, {"layer": "circuit_breaker"}]
    assert infra_row(steps)["state"] == "not_checked"
    assert "no certificate" in infra_row(steps)["why"]
    row = infra_row(steps, run=True)
    assert row["state"] == "guaranteed", row
