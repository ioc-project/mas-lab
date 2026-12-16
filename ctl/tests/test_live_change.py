#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One vocabulary for declaring and doing live changes: paths, coverage, measured diffs, the manifest."""

from __future__ import annotations

import inspect

import pytest
from mas.ctl.session.live_change import (
    apply_overrides,
    assignments_for,
    change_findings,
    changed_paths,
    introduced_findings,
    manifest_findings,
    registered_readers,
)
from mas.runtime.boundary.control.contract import ControlContract
from mas.runtime.boundary.control.effects import EFFECTS, covers, parse_path
from mas.runtime.session.spec_revision import SpecDelta

SPEC = {"models": [{"id": "main", "model": "gpt-5", "temperature": 0.7, "reasoning": {"effort": "low"}}]}


def test_the_cli_override_grammar_is_the_vocabulary() -> None:
    assert parse_path(".agent.spec.models[main].temperature").root == "agent"
    assert parse_path(".session.queue").root == "session"
    with pytest.raises(ValueError):
        parse_path(".agent.spec.models[")


def test_a_pattern_covers_the_paths_below_it() -> None:
    assert covers([".agent.spec.models[*].temperature"], ".agent.spec.models[main].temperature")
    assert covers([".agent.spec.models[*].reasoning"], ".agent.spec.models[main].reasoning.effort")
    assert covers([".agent.spec.models[main].temperature"], ".agent.spec.models[main].temperature")
    assert not covers([".agent.spec.models[main].temperature"], ".agent.spec.models[other].temperature")
    assert not covers([".session.queue"], ".session.history")
    assert not covers([], ".session.queue")


def test_changed_paths_are_measured_with_rows_matched_by_identity() -> None:
    after = {"models": [{"id": "main", "model": "gpt-5", "temperature": 0.2, "reasoning": {"effort": "high"}}]}
    assert changed_paths(SPEC, after) == [
        ".agent.spec.models[main].reasoning.effort",
        ".agent.spec.models[main].temperature",
    ]
    assert changed_paths(SPEC, SPEC) == []
    added = {"models": [*SPEC["models"], {"id": "b", "model": "x"}]}
    assert changed_paths(SPEC, added) == [".agent.spec.models[b]"]


def test_the_override_code_applies_a_change_like_the_cli_does() -> None:
    spec = {"models": [dict(SPEC["models"][0])]}
    delta = SpecDelta("overrides", {"assignments": assignments_for({".agent.spec.models[main].temperature": 0.2})})
    apply_overrides(spec, delta)
    assert spec["models"][0]["temperature"] == 0.2


def test_a_change_is_judged_on_what_it_did_not_on_what_it_named() -> None:
    after = {"models": [{**SPEC["models"][0], "temperature": 0.2}]}
    writes = frozenset({".agent.spec.models[*].temperature"})
    readers = registered_readers()
    assert change_findings(SPEC, after, reads=None, writes=writes, readers=readers) == []
    wider = {"models": [{**after["models"][0], "top_p": 0.5}]}
    [finding] = change_findings(SPEC, wider, reads=None, writes=writes, readers=readers)
    assert "top_p" in finding and "did not declare" in finding
    [nobody] = change_findings(SPEC, {**SPEC, "description": "new words"}, reads=None, writes=None, readers=readers)
    assert "no plugin declares it reads" in nobody


def test_only_findings_the_change_introduces_count() -> None:
    broken = {"models": [{"id": "main", "model": "gpt-5", "reasoning": {"effort": "hgih"}}]}
    assert introduced_findings(broken, broken) == []
    assert any("reasoning.effort" in f for f in introduced_findings(SPEC, broken))
    assert any(
        "temperature" in f for f in introduced_findings(SPEC, {"models": [{**SPEC["models"][0], "temperature": "hot"}]})
    )


def test_a_plugin_manifest_is_checked_when_it_attaches() -> None:
    good = {"effects": {"reads": [".agent.spec.models[*].temperature"], "writes": [".session.queue"]}}
    assert manifest_findings(good, plugin="p") == []
    assert manifest_findings({}, plugin="p") == []
    [syntax] = manifest_findings({"effects": {"writes": [".agent.spec.models["]}}, plugin="p")
    assert "effects.writes" in syntax
    [unknown] = manifest_findings({"effects": {"reads": [".agent.spec.nothing_here"]}}, plugin="p")
    assert "does not declare" in unknown
    [keys] = manifest_findings({"effects": {"reed": []}}, plugin="p")
    assert "only reads and writes" in keys


def test_every_control_method_declares_its_effects() -> None:
    methods = {name for name, member in inspect.getmembers(ControlContract) if inspect.isfunction(member)}
    methods -= {"scoped"}  # narrows a handle; it changes nothing
    methods = {m for m in methods if not m.startswith("__")}
    assert methods <= set(EFFECTS), sorted(methods - set(EFFECTS))
    for effects in EFFECTS.values():
        for op, path in effects:
            assert op in {"read", "write"}
            parse_path(path)


def test_mas_ctl_validate_checks_the_effects_of_a_library_row() -> None:
    from mas.ctl.validate import validate_data

    def row(effects: dict) -> dict:
        return {
            "apiVersion": "mas/v1",
            "kind": "Library",
            "metadata": {"name": "l"},
            "plugins": [
                {
                    "type": "governance",
                    "name": "g",
                    "urn": "x.g",
                    "module": "m",
                    "class": "C",
                    "attributes": {"effects": effects},
                }
            ],
        }

    good = validate_data(row({"writes": [".session.queue"]}), kind="library", resolve_refs=False)
    assert not [i for i in good.issues if "effects" in i.message]
    bad = validate_data(row({"writes": [".agent.spec.nothing_here"]}), kind="library", resolve_refs=False)
    assert any("does not declare" in i.message for i in bad.issues)


def test_a_session_plugin_without_effects_is_flagged_but_still_valid() -> None:
    from mas.ctl.session.live_change import undeclared_finding

    assert "not verified" in undeclared_finding({"type": "governance", "name": "x"})
    assert undeclared_finding({"type": "governance", "name": "x", "attributes": {"effects": {"reads": []}}}) is None
    assert undeclared_finding({"type": "layer", "name": "x"}) is None
