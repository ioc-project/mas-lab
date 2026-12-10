#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Certificates are kept per plugin and params, go stale when anything they depend on changes, and ``verify`` says
what a spec is guaranteed from them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.testkit import catalog, certify, verify
from mas.testkit.validate import main

GOOD = """
from mas.runtime.system_plugins.contract import SystemPluginBase, ToolDefinition, UnknownSystemToolError


class Mine(SystemPluginBase):
    name = "mine"
    VERSION = 1

    def __init__(self, **settings):
        self.settings = settings

    def tools(self, ctx=None):
        return (ToolDefinition(name="bump", description="count", parameters={"type": "object"}),)

    def bind(self, session):
        return {"n": 0}

    async def acall(self, tool, args, *, state, context):
        if tool != "bump":
            raise UnknownSystemToolError(tool)
        state["n"] += 1
        return state["n"]

    def snapshot(self, state):
        return dict(state)

    def restore(self, snapshot):
        return dict(snapshot)
"""

BAD = GOOD.replace("return dict(state)", "return {'n': state['n'], 'at': object()}")


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")
    return tmp_path / "store"


@pytest.fixture
def plugin(tmp_path) -> Path:
    folder = tmp_path / "plugin"
    folder.mkdir()
    (folder / "mine.py").write_text(GOOD)
    return folder / "mine.py"


def test_a_certificate_is_kept_and_valid(plugin, store) -> None:
    target = f"{plugin}:Mine"
    assert certify.lookup("system_plugin", target)[0] == "missing"
    cert = certify.issue("system_plugin", target)
    assert cert["holds"] is True
    assert cert["summary"]["ok"] == len(catalog.invariants_of("system_plugin"))
    assert len(list(store.rglob("*.json"))) == 1
    state, kept, changed = certify.lookup("system_plugin", target)
    assert (state, changed) == ("valid", [])
    assert kept["fingerprint"] == cert["fingerprint"]


def test_changing_the_plugin_makes_it_stale(plugin) -> None:
    target = f"{plugin}:Mine"
    certify.issue("system_plugin", target)
    plugin.write_text(GOOD.replace("VERSION = 1", "VERSION = 2"))
    state, _, changed = certify.lookup("system_plugin", target)
    assert (state, changed) == ("stale", ["plugin"])
    certify.issue("system_plugin", target)
    assert certify.lookup("system_plugin", target)[0] == "valid"


def test_changing_the_checks_or_the_kernel_makes_it_stale(plugin, monkeypatch) -> None:
    target = f"{plugin}:Mine"
    certify.issue("system_plugin", target)
    real = certify.fingerprint
    for part in ("kernel", "checks"):
        monkeypatch.setattr(certify, "fingerprint", lambda *a, p=part: {**real(*a), p: "other"})
        assert certify.lookup("system_plugin", target)[2] == [part]


def test_params_are_part_of_the_certificate(plugin) -> None:
    target = f"{plugin}:Mine"
    certify.issue("system_plugin", target, {"a": 1})
    assert certify.lookup("system_plugin", target, {"a": 1})[0] == "valid"
    assert certify.lookup("system_plugin", target, {"a": 2})[0] == "missing"
    assert certify.lookup("system_plugin", target)[0] == "missing"


def test_a_failing_plugin_gets_a_certificate_that_does_not_hold(plugin) -> None:
    plugin.write_text(BAD)
    cert = certify.issue("system_plugin", f"{plugin}:Mine")
    assert cert["holds"] is False
    assert "SP-03" in {i["id"] for i in cert["invariants"] if i["verdict"] == "fail"}


@pytest.fixture
def no_assembler_kit(monkeypatch):
    """The catalogue as it was before the assembler kit: a category with a reason and no contract."""
    from mas.testkit import catalog

    real = catalog.load()
    kinds = {k: v for k, v in real["kinds"].items() if k != "assembler"}
    ledger = {
        "assembler": {
            "reason": "no kit: assembling a prompt within the token budget",
            "slots": [{"path": "assembler", "shape": "one"}],
        }
    }
    monkeypatch.setattr(catalog, "load", lambda: {**real, "kinds": kinds, "uncovered": ledger})


def test_there_is_no_certificate_for_a_kind_without_a_contract(no_assembler_kit) -> None:
    assert certify.lookup("assembler", "assembler")[0] == "no_contract"
    with pytest.raises(ValueError, match="no contract"):
        certify.issue("assembler", "assembler")


def test_plugins_of_a_spec() -> None:
    spec = {
        "design_pattern": {"type": "react", "params": {"max_rounds": 3}},
        "system_plugins": ["timer", {"inbox": {"x": 1}}, {"type": "mine", "ref": "m.py:Mine"}],
        "governance": [{"budget": {}}],
        "communication": {"receive_api": "inbox"},
    }
    got = {(p["slot"], p["name"], tuple(p["params"].items()), p["ref"]) for p in verify.plugins_of(spec)}
    assert got == {
        ("design_pattern", "react", (("max_rounds", 3),), None),
        ("communication.receive_api", "inbox", (), None),
        ("governance", "budget", (), None),
        ("system_plugins", "timer", (), None),
        ("system_plugins", "inbox", (("x", 1),), None),
        ("system_plugins", "mine", (), "m.py:Mine"),
    }


def test_a_slot_of_a_kind_with_no_contract_is_listed_with_its_reason(no_assembler_kit) -> None:
    (entry,) = verify.plugins_of({"assembler": "assembler"})
    assert entry["kind"] == "assembler"
    got = verify.check_plugin(entry, run=False)
    assert got["state"] == "no_contract"
    assert "no kit yet" in got["why"] or "token budget" in got["why"]


def test_verify_reports_guaranteed_unknown_and_violated(plugin, tmp_path, no_assembler_kit) -> None:
    agents = {"a": {"spec": {"system_plugins": [{"type": "mine", "ref": f"{plugin}:Mine"}], "assembler": "assembler"}}}
    first = verify.verify(agents)
    states = {p["name"]: p["state"] for p in first["agents"]["a"]["plugins"]}
    assert states == {"assembler": "no_contract", "mine": "missing"}
    assert first["ok"] is True  # nothing is known to fail
    assert verify.verify(agents, strict=True)["ok"] is False  # but not everything is known to hold

    ran = verify.verify(agents, run=True)
    mine = next(p for p in ran["agents"]["a"]["plugins"] if p["name"] == "mine")
    assert (mine["state"], mine["custom"]) == ("certified", True)
    assert "properties guaranteed" in verify.render(ran, verbose=True)
    assert "properties guaranteed" not in verify.render(ran)  # the default shows what is wrong, and totals

    plugin.write_text(BAD)
    bad = verify.verify(agents, run=True)
    assert bad["ok"] is False
    mine = next(p for p in bad["agents"]["a"]["plugins"] if p["name"] == "mine")
    assert "restorable" in [p["id"] for p in mine["properties"] if p["state"] == "violated"]


def test_verify_fails_on_a_finding_the_caller_made() -> None:
    report = verify.verify({"a": {"spec": {}, "findings": ["design pattern 'x' needs system_plugin timer"]}})
    assert report["ok"] is False
    assert "needs_met" in verify.render(report)


def test_verify_through_the_command_line(plugin, capsys, monkeypatch) -> None:
    import io
    import sys

    agents = {"a": {"spec": {"system_plugins": [{"type": "mine", "ref": f"{plugin}:Mine"}]}}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"agents": agents, "run": True})))
    assert main(["verify", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["agents"]["a"]["plugins"][0]["state"] == "certified"
    assert main(["certify", "system_plugin", f"{plugin}:Mine"]) == 0


def test_a_certificate_names_its_subject_and_has_an_identity(plugin) -> None:
    cert = certify.issue("system_plugin", f"{plugin}:Mine", {"a": 1})
    assert cert["schema"] == certify.SCHEMA
    assert cert["id"].startswith("sha256:")
    who = cert["subject"]
    assert (who["kind"], who["name"], who["custom"], who["params"]) == ("system_plugin", "mine", True, {"a": 1})
    assert who["class"].endswith(":Mine")
    assert set(cert["fingerprint"]) == {"plugin", "kernel", "checks", "params"}
    assert set(cert["versions"]) == {"runtime", "testkit"}
    again = certify.issue("system_plugin", f"{plugin}:Mine", {"a": 1})
    assert again["id"] == cert["id"]  # same subject, same code, same verdicts: the same identity


def test_a_registered_plugin_has_its_urn_and_package(store) -> None:
    cert = certify.issue("system_plugin", "timer")
    who = cert["subject"]
    assert who["urn"] == "mas.system_plugin.timer"
    assert who["custom"] is False
    assert who["package"]


def test_an_edited_certificate_is_invalid(plugin, store) -> None:
    certify.issue("system_plugin", f"{plugin}:Mine")
    (path,) = store.rglob("*.json")
    edited = json.loads(path.read_text())
    edited["invariants"][0]["verdict"] = "ok" if edited["invariants"][0]["verdict"] != "ok" else "fail"
    path.write_text(json.dumps(edited))
    assert certify.lookup("system_plugin", f"{plugin}:Mine")[0] == "invalid"
    path.write_text("not json")
    assert certify.lookup("system_plugin", f"{plugin}:Mine")[0] == "invalid"


def test_the_store_is_listed_with_the_state_of_each_certificate(plugin) -> None:
    certify.issue("system_plugin", f"{plugin}:Mine")
    certify.issue("system_plugin", "timer")
    plugin.write_text(GOOD.replace("VERSION = 1", "VERSION = 3"))
    states = {r["name"]: r["state"] for r in certify.listing()}
    assert states == {"mine": "stale", "timer": "valid"}


def test_verify_complete_fails_on_a_gap(plugin) -> None:
    agents = {"a": {"spec": {"system_plugins": [{"type": "mine", "ref": f"{plugin}:Mine"}]}}}
    assert verify.verify(agents, run=True)["ok"] is True
    assert verify.verify(agents, run=True, complete=True)["ok"] is False


def test_composition_says_what_the_agent_guarantees_by_class() -> None:
    from mas.testkit.verify import composition

    props = [
        {"id": "a", "class": "safety", "composes": True, "state": "guaranteed"},
        {"id": "b", "class": "safety", "composes": True, "state": "gap"},
        {"id": "c", "class": "liveness", "composes": False, "state": "guaranteed"},
        {"id": "d", "class": "mealy", "composes": True, "state": "guaranteed"},
    ]
    got = composition({"plugins": [{"kind": "k", "name": "n", "ref": None, "properties": props}]})
    assert got["classes"]["safety"]["state"] == "partial"
    assert got["classes"]["mealy"]["state"] == "guaranteed"
    assert got["not_composing"] == ["k.c"]
    unknown = composition({"plugins": [{"kind": "x", "name": "y", "ref": None, "state": "missing", "why": "no"}]})
    assert unknown["unknown_plugins"]


def test_verify_default_shows_only_what_is_wrong_and_require_asks_for_a_guarantee(plugin) -> None:
    agents = {"a": {"spec": {"system_plugins": [{"type": "mine", "ref": f"{plugin}:Mine"}]}, "findings": []}}
    ran = verify.verify(agents, run=True)
    quiet, gaps, loud = verify.render(ran), verify.render(ran, gaps=True), verify.render(ran, verbose=True)
    assert "guaranteed" in quiet and "gap " not in quiet
    assert len(quiet.splitlines()) <= len(gaps.splitlines()) < len(loud.splitlines())
    props = [p for pl in ran["agents"]["a"]["plugins"] for p in pl.get("properties", [])]
    held = next(p["id"] for p in props if p["state"] == "guaranteed")
    ok = verify.verify(agents, require=[held])
    assert ok["ok"] and ok["agents"]["a"]["required"][0]["state"] == "guaranteed"
    crafted = {
        "plugins": [
            {
                "kind": "k",
                "name": "n",
                "ref": None,
                "custom": False,
                "state": "certified",
                "certificate": "sha256:x",
                "properties": [{"id": "open_one", "class": "safety", "composes": True, "state": "not_checked"}],
            }
        ],
        "spec_properties": [],
    }
    rows = verify.required(crafted, ["open_one", "no_such_guarantee", "safety"])
    assert [r["state"] for r in rows] == ["not_guaranteed", "absent", "not_guaranteed"]
    report = {"agents": {"a": {**crafted, "required": rows, "composition": verify.composition(crafted)}}, "ok": False}
    assert "required no_such_guarantee: FAILED" in verify.render(report)
