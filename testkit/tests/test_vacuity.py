#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An invariant that no registered plugin of its kind runs is flagged, and ``certify-all`` fails on it: a check that
is skipped or outside the contract on every plugin could never turn a broken plugin red."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.testkit import catalog, certify, validate

KIND = "scheduler"


def _cert(plugin: str, verdicts: dict[str, str]) -> dict:
    rows = [{"id": i, "statement": "s", "verdict": v, "detail": "d"} for i, v in verdicts.items()]
    return {"id": plugin, "invariants": rows, "holds": all(v == "ok" for v in verdicts.values())}


def _all(verdict: str = "ok") -> dict[str, str]:
    return {i: verdict for i in catalog.invariants_of(KIND)}


@pytest.fixture
def plugins(monkeypatch: pytest.MonkeyPatch):
    """Two registered plugins whose certificates the test chooses."""
    certs: dict[str, dict] = {}
    monkeypatch.setattr(certify, "registered", lambda kind: ["a", "b"])
    monkeypatch.setattr(certify, "issue", lambda kind, name, *a, **k: certs[name])
    return certs


def test_an_invariant_that_ran_on_one_plugin_is_not_vacuous() -> None:
    a, b = _all(), {i: "ok" for i in list(_all())[:3]}  # b leaves the rest outside its contract
    assert certify.vacuous(KIND, [_cert("a", a), _cert("b", b)]) == []


def test_an_invariant_skipped_or_outside_on_every_plugin_is_vacuous() -> None:
    ids = list(_all())
    a = {i: "ok" for i in ids[1:]}  # ids[0] is outside the contract of a
    b = {**{i: "ok" for i in ids[2:]}, ids[1]: "skip"}  # ids[1] is skipped on b but ran on a; ids[0] is outside on b
    assert certify.vacuous(KIND, [_cert("a", a), _cert("b", b)]) == [ids[0]]
    skipped = certify.vacuous(KIND, [_cert("a", {**a, ids[1]: "skip"}), _cert("b", b)])
    assert skipped == [ids[0], ids[1]]


def test_a_failing_invariant_ran_and_is_not_vacuous() -> None:
    assert certify.vacuous(KIND, [_cert("a", _all("fail"))]) == []


def test_certify_all_flags_a_vacuous_invariant_and_fails(plugins, tmp_path: Path, capsys) -> None:
    ids = list(_all())
    plugins["a"] = _cert("a", {i: "ok" for i in ids[1:]})
    plugins["b"] = _cert("b", {i: "ok" for i in ids[1:]})
    report = certify.issue_all([KIND], vacuity=True)
    assert [(r["kind"], r["invariant"]) for r in report["vacuous"]] == [(KIND, ids[0])]
    assert validate.main(["certify-all", "--kind", KIND, "--out", str(tmp_path)]) == 1
    assert f"VACUOUS {KIND} * {ids[0]}" in capsys.readouterr().out


def test_certify_all_passes_when_every_invariant_runs_somewhere(plugins, tmp_path: Path) -> None:
    plugins["a"] = _cert("a", _all())
    plugins["b"] = _cert("b", {})
    assert certify.issue_all([KIND], vacuity=True)["vacuous"] == []
    assert validate.main(["certify-all", "--kind", KIND, "--out", str(tmp_path)]) == 0


def test_no_vacuity_is_claimed_when_a_plugin_was_not_certified(plugins, monkeypatch) -> None:
    plugins["a"] = _cert("a", {})  # nothing ran, but b is not built, so the kind was not judged whole
    monkeypatch.setattr(certify, "issue", lambda kind, name, *a, **k: plugins[name])
    plugins.pop("b", None)
    report = certify.issue_all([KIND], vacuity=True)
    assert report["vacuous"] == [] and [r["plugin"] for r in report["uncertifiable"]] == ["b"]


def test_the_check_is_on_unless_switched_off(plugins, tmp_path: Path) -> None:
    plugins["a"] = _cert("a", {})
    plugins["b"] = _cert("b", {})
    assert certify.issue_all([KIND])["vacuous"] != []
    assert validate.main(["certify-all", "--kind", KIND, "--out", str(tmp_path)]) == 1
    assert validate.main(["certify-all", "--kind", KIND, "--out", str(tmp_path), "--no-vacuity"]) == 0


def test_the_parallel_run_passes_the_flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(certify, "issue_all", lambda names, **k: seen.append(k["vacuity"]) or {"vacuous": []})
    assert certify._issue_kind_worker((KIND, None, None, True)) == {"vacuous": []}
    assert seen == [True]
