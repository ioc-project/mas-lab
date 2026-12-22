#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``team``: one team policy compiled to the tables and wiring of every agent, byte for byte the same each time, and the
team it writes passes the whole-team checks of ``mas-ctl verify --mas``."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from mas.library.standard.plugins.policy_compile.team import FORMAT, TeamPolicyCompiler
from mas.runtime.contracts.policy_importer import Unsupported
from mas.runtime.machines import spec
from mas.runtime.registry import get_registry
from mas.testkit import certify, verify
from mas.testkit.contracts.policy_compiler import PolicyCompilerSubject, _Shipped, run_invariants

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs" / "examples" / "team_policy"
DOC = TeamPolicyCompiler.EXAMPLES[0]["document"]


def compiled(document=DOC) -> dict[str, str]:
    return TeamPolicyCompiler().compile(copy.deepcopy(document))


def test_a_policy_becomes_the_peers_budget_and_steps_of_each_agent() -> None:
    files = compiled()
    assert sorted(files) == sorted(
        [
            "team.yaml",
            *(
                f"{a}/{f}"
                for a in ("planner", "researcher", "reviewer")
                for f in ("policy.yaml", "budget.machine.yaml", "workflow.machine.yaml")
            ),
        ]
    )
    planner = yaml.safe_load(files["planner/policy.yaml"])
    assert planner["communication"] == {"peers": ["researcher", "reviewer"]}  # it delegates: it waits for them
    assert planner["budget"] == {"total": 900, "slices": {"researcher": 300, "reviewer": 100}}
    assert planner["approvals"] == {"sign_off": "manager"}
    reviewer = yaml.safe_load(files["reviewer/policy.yaml"])
    assert reviewer["communication"] == {"peers": ["planner"], "send_api": [{"type": "send", "intents": ["inform"]}]}
    budget = spec.loads(files["planner/budget.machine.yaml"])
    assert [(c.name, c.on_send, c.on_receive) for c in budget.carries] == [("slice", "delegate", "")]
    taker = spec.loads(files["researcher/budget.machine.yaml"])
    assert [(c.name, c.on_send, c.on_receive) for c in taker.carries] == [("slice", "", "granted")]
    flow = spec.loads(files["reviewer/workflow.machine.yaml"])
    assert [(c.name, c.type, c.values, c.on_send, c.on_receive) for c in flow.carries] == [
        ("done", "symbol", ("research", "review"), "announce", "heard")
    ]


def test_the_same_policy_gives_the_same_bytes_in_any_order_of_its_keys() -> None:
    a = compiled()
    assert a == compiled()
    shuffled = {k: DOC[k] for k in reversed(list(DOC))}
    shuffled["agents"] = {k: DOC["agents"][k] for k in reversed(list(DOC["agents"]))}
    assert compiled(shuffled) == a
    other = {**DOC, "delegations": [{**DOC["delegations"][0], "slice": 301}, DOC["delegations"][1]]}
    assert compiled(other) != a


def test_what_is_refused_is_named() -> None:
    for bad in TeamPolicyCompiler.UNSUPPORTED:
        with pytest.raises(Unsupported, match=bad["construct"]):
            compiled(bad["document"])


@pytest.mark.parametrize(
    ("edit", "named"),
    [
        (lambda d: d["delegations"].append({"from": "planner", "to": "researcher", "slice": 5}), "is given twice"),
        (
            lambda d: d["delegations"].append({"from": "researcher", "to": "planner", "slice": 1}),
            "agents wait for each other",
        ),
        (lambda d: d["delegations"].append({"from": "planner", "to": "planner", "slice": 1}), "sends to itself"),
        (lambda d: d["delegations"][0].update(slice=0), "at least 1"),
        (lambda d: d["delegations"][0].update(slice=901), "hands on"),
        (lambda d: d["steps"].append({"id": "review", "agent": "planner"}), "given twice"),
        (lambda d: d["steps"][0].update(after="sign_off"), "steps follow each other"),
        (lambda d: d["steps"][1].update(after="nowhere"), "not in the policy"),
        (lambda d: d["agents"].update(Bad_Name={}), "not a name"),
        (lambda d: d["steps"][2]["approval"].update(who="x"), "who"),
        (lambda d: d.update(schema="team-policy/v2"), "team-policy/v2"),
        (lambda d: d.update(agents={}), "names no agent"),
        (lambda d: d["steps"][1].update(after=d["steps"][1]["id"]), "follows itself"),
    ],
)
def test_a_policy_that_no_table_can_repair_is_refused_by_name(edit, named: str) -> None:
    doc = copy.deepcopy(DOC)
    edit(doc)
    with pytest.raises(ValueError, match=named):
        compiled(doc)


def test_an_agent_that_signals_is_not_one_that_waits() -> None:
    """A step that another agent follows is announced by a message that is not waited for: no ring of waits."""
    doc = {
        "schema": FORMAT,
        "name": "loop",
        "agents": {"a": {"funded": 10}, "b": {}},
        "delegations": [{"from": "a", "to": "b", "slice": 5}],
        "steps": [
            {"id": "one", "agent": "a"},
            {"id": "two", "agent": "b", "after": "one"},
            {"id": "three", "agent": "a", "after": "two"},
        ],
    }
    files = compiled(doc)
    assert yaml.safe_load(files["b/policy.yaml"])["communication"]["send_api"] == [
        {"type": "send", "intents": ["inform"]}
    ]
    assert yaml.safe_load(files["a/policy.yaml"])["communication"] == {"peers": ["b"]}


def test_the_registry_has_the_compiler_under_its_kind() -> None:
    assert get_registry().resolve_by_type("policy_compiler", "team").load_class() is TeamPolicyCompiler


def test_the_kit_holds_for_the_compiler() -> None:
    rows = run_invariants(PolicyCompilerSubject(TeamPolicyCompiler, "team"))
    assert [r[2] for r in rows] == ["ok"] * len(rows), rows


def test_the_example_on_disk_is_what_the_compiler_gives() -> None:
    from mas.library.standard.plugins.policy_import.hosting import read_document

    files = compiled(read_document(EXAMPLE / "research.policy.yaml"))
    on_disk = {
        str(p.relative_to(EXAMPLE / "research.compiled")): p.read_text()
        for p in (EXAMPLE / "research.compiled").rglob("*")
        if p.is_file()
    }
    assert on_disk == files


def test_the_compiled_team_passes_verify_mas_as_the_command_runs_it(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")
    subject = PolicyCompilerSubject(TeamPolicyCompiler, "team")
    for document in (ex["document"] for ex in TeamPolicyCompiler.EXAMPLES):
        with _Shipped(subject.compiled(document)) as shipped:
            agents = {a: {"spec": s} for a, s in shipped.specs().items()}
            report = verify.verify(agents, mas=True)
        rows = {r["id"]: r["state"] for r in report["whole_mas"]["rows"]}
        assert report["whole_mas"]["ok"] is True and set(rows.values()) <= {"proven", "bounded"}, report["whole_mas"]
        assert set(rows) == {"WM-1", "WM-2", "WM-3", "WM-4"}


def test_an_agent_that_takes_no_part_in_the_budget_gets_no_budget_table() -> None:
    doc = copy.deepcopy(DOC)
    doc["agents"]["observer"] = {}
    files = compiled(doc)
    assert not any(name.startswith("observer") and "budget" in name for name in files), sorted(files)
    assert any(name.startswith("planner") and "budget" in name for name in files)


def test_the_contract_file_stands_alone() -> None:
    """The contract is only declarations: run on its own, it gives the same protocol with no help from the package."""
    import runpy

    from mas.library.standard.plugins.policy_compile import contract

    names = runpy.run_path(contract.__file__)
    assert names["PolicyCompiler"].__name__ == "PolicyCompiler"
    assert isinstance(TeamPolicyCompiler(), contract.PolicyCompiler)
