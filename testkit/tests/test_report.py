#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The report of a check: grouped by severity, class and tier, the violated properties with what they are and where,
short by default, with ``--details`` and ``--trace`` for more; the same data as JSON."""

from __future__ import annotations

import json

import pytest
from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
from mas.testkit import catalog, certify, report, verify
from mas.testkit.contracts import base
from mas.testkit.validate import main
from skill_tools_bases import RaisesOnBadName

KIND = "skill_tools"


class Crashes(RaisesOnBadName, SkillToolsPlugin):
    """A deliberately broken plugin: a tool name the file system cannot take is raised."""


# KT-10 is a high-severity property, KT-03 and KT-11 medium ones
FAILED = {"KT-10": "an unload was accepted without permission", "KT-03": "read_skill_file raised OSError"}


def _rows(failed=FAILED):
    return [
        (i, st, "fail" if i in failed else "ok", failed.get(i, ""))
        for i, st in catalog.invariants_of(KIND).items()
        if i != "KT-12"
    ] + [("KT-12", "allowed tools", "skip", "no governance plugin")]


TRACES = {"KT-10": "Traceback (most recent call last):\n  File x.py, line 3, in _unload\nAssertionError: boom"}


def test_a_report_groups_by_severity_class_and_tier_with_the_rating() -> None:
    data = report.build(KIND, "Mine", _rows(), traces=TRACES)
    text = report.render(data)
    assert data["ok"] is False and data["rating"]["grade"] in "ABCDE"
    for part in (
        "grade",
        "score",
        "by severity:",
        "by class:",
        "by tier:",
        "high",
        "medium",
        "low",
        "security",
        "sanity",
    ):
        assert part in text, part
    assert data["rating"]["by_severity"]["high"]["violated"] == 1


def test_violations_come_most_severe_first_with_their_labels_and_the_plugin() -> None:
    data = report.build(KIND, "Mine", _rows())
    sev = [v["severity"] for v in data["violations"]]
    assert sev == sorted(sev, key=report.SEVERITIES.index) and sev[0] == "high"
    first = data["violations"][0]
    assert {"property", "severity", "class", "tier", "statement", "plugin", "invariants"} <= set(first)
    assert first["plugin"] == "skill_tools Mine" and first["invariants"][0]["id"] == "KT-10"
    text = report.render(data)
    assert "[high] security/sanity  unload_permitted  (KT-10)  plugin: skill_tools Mine" in text
    assert first["statement"] in text


def test_the_short_report_says_which_flag_shows_the_trace_and_hides_the_rest() -> None:
    data = report.build(KIND, "Mine", _rows(), traces=TRACES)
    text = report.render(data)
    assert "re-run with --trace for the failing trace" in text
    assert "AssertionError: boom" not in text and "an unload was accepted" not in text
    assert "PASS" not in text


def test_details_add_every_message_and_the_skipped_reasons() -> None:
    text = report.render(report.build(KIND, "Mine", _rows()), details=True)
    assert "KT-10: an unload was accepted without permission" in text
    assert "SKIP  KT-12" in text and "no governance plugin" in text and "PASS  KT-01" in text


def test_the_trace_flag_prints_the_failing_trace_and_drops_the_hint() -> None:
    data = report.build(KIND, "Mine", _rows(), traces=TRACES, with_traces=True)
    text = report.render(data, trace=True)
    assert "AssertionError: boom" in text and "re-run with --trace" not in text
    assert data["violations"][0]["invariants"][0]["trace"] == TRACES["KT-10"]
    assert "AssertionError: boom" not in json.dumps(report.build(KIND, "Mine", _rows(), traces=TRACES))


def test_a_passing_plugin_has_no_violation_and_no_hint() -> None:
    data = report.build(KIND, "Mine", _rows({}))
    assert data["ok"] and data["violations"] == [] and data["hint"] is None
    assert "re-run" not in report.render(data) and "holds" in report.render(data)


def test_a_failure_outside_the_catalogue_is_still_listed() -> None:
    rows = [("ZZ-01", "a statement", "fail", "it broke")]
    text = report.render(report.build("no_such_kind", "p", rows))
    assert "ZZ-01" in text and "it broke" in text and "unrated" in text


def test_run_all_keeps_the_trace_of_a_failure_and_clears_it_next_time() -> None:
    invariants, invariant = base.make_registry()

    @invariant("X-01", "fails")
    def _bad(s):
        raise AssertionError("counter-example 42")

    @invariant("X-02", "holds")
    def _ok(s):
        return None

    base.run_all(invariants, None)
    assert "counter-example 42" in base.TRACES["X-01"] and "X-02" not in base.TRACES
    base.run_all(invariants, None, ["X-02"])
    assert base.TRACES == {}


def test_the_command_line_default_trace_details_and_json(capsys, tmp_path) -> None:
    target = f"{__name__}:Crashes"  # a plugin that breaks invariants
    assert main([KIND, target]) == 1
    short = capsys.readouterr().out
    assert "by severity:" in short and "re-run with --trace for the failing trace" in short
    assert "Traceback" not in short
    assert main([KIND, target, "--trace"]) == 1
    assert "Traceback" in capsys.readouterr().out
    assert main([KIND, target, "--details"]) == 1
    assert "PASS" in capsys.readouterr().out
    assert main([KIND, target, "--json", "--trace"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and data["violations"] and "trace" in data["violations"][0]["invariants"][0]
    assert {"rating", "invariants", "target"} <= set(data)


def test_a_design_pattern_trace_flag_with_a_directory_still_writes_the_runs(capsys, tmp_path) -> None:
    assert main(["design_pattern", "react", "--only", "DP-01", "--trace", str(tmp_path)]) == 0
    assert list(tmp_path.glob("*.json"))
    assert "grade" in capsys.readouterr().out


def test_verify_lists_violations_by_severity_and_points_to_the_trace(monkeypatch) -> None:
    prop = {
        "id": "unload_permitted",
        "class": "security",
        "tier": "sanity",
        "severity": "high",
        "composes": True,
        "state": "violated",
        "invariants": ["KT-10"],
        "statement": "An unload is refused unless the agent allowed it.",
        "why": "KT-10: an unload was accepted",
    }
    plugin = {
        "kind": KIND,
        "name": "mine",
        "ref": None,
        "custom": False,
        "state": "violated",
        "certificate": "sha256:x",
        "properties": [prop],
    }
    agent = {"plugins": [plugin], "spec_properties": []}
    full = {"agents": {"a": {**agent, "required": [], "composition": verify.composition(agent)}}, "ok": False}
    short = verify.render(full)
    assert "VIOLATED [high] security/sanity  unload_permitted (KT-10)" in short
    assert "An unload is refused" in short and "an unload was accepted" not in short
    assert "violated by severity: 1 high, 0 medium, 0 low" in short
    assert "--trace for the failing trace" in short and "--details for the messages" in short
    both = verify.render(full, details=True, trace=True)
    assert "an unload was accepted" in both and f"mas-ctl verify --plugin {KIND} mine --trace" in both
    assert "re-run with" not in both


@pytest.mark.parametrize("flag", ["--trace", "--details"])
def test_certify_takes_the_same_flags(flag, capsys, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(certify, "store_dir", lambda: tmp_path / "store")
    target = f"{__name__}:Crashes"
    assert main(["certify", KIND, target, flag]) == 1
    out = capsys.readouterr().out
    assert "by severity:" in out and "certificate sha256:" in out
