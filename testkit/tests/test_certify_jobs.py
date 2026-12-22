#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``certify-all --jobs N`` certifies kinds in several processes and reports what one process would; a kind whose
process raised, died or hung is reported alone, and certifying nothing is a failure."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from mas.testkit import certify, validate

KINDS = ["comm_pattern", "turn_end"]


def _real(args: tuple) -> dict[str, Any]:
    kind_name, out, changed, vacuity = args
    return certify.issue_all([kind_name], out=out, changed=changed, jobs=1, vacuity=vacuity)


def raises_for_turn_end(args: tuple) -> dict[str, Any]:
    """A worker (it runs in the child process) that raises for one kind and works for the others."""
    if args[0] == "turn_end":
        raise RuntimeError("boom")
    return _real(args)


def dies_for_turn_end(args: tuple) -> dict[str, Any]:
    if args[0] == "turn_end":
        os._exit(7)  # the process is gone, as if the OS killed it
    return _real(args)


def hangs_for_turn_end(args: tuple) -> dict[str, Any]:
    if args[0] == "turn_end":
        time.sleep(600)
    return _real(args)


@pytest.fixture(autouse=True)
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The store of the process and, being inherited, of its children: nothing lands in the user's cache."""
    path = tmp_path / "store"
    monkeypatch.setenv("MAS_CERTIFICATES_DIR", str(path))
    return path


def _ids(report: dict) -> dict:
    return {key: sorted(map(str, (sorted(row.items()) for row in rows))) for key, rows in report.items()}


def test_jobs_gives_the_report_of_a_single_process(tmp_path: Path) -> None:
    several = certify.issue_all(KINDS, out=tmp_path / "several", jobs=2)
    single = certify.issue_all(KINDS, out=tmp_path / "single")
    assert several["certified"], "nothing was certified: the comparison proves nothing"
    assert {r["kind"] for r in several["certified"]} == set(KINDS)
    assert _ids(several) == _ids(single)
    assert list((tmp_path / "several").rglob("*.json"))


def test_a_worker_that_raises_blames_its_kind_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(certify, "_issue_kind_worker", raises_for_turn_end)
    report = certify.issue_all(KINDS, out=tmp_path, jobs=2)
    blamed = report["uncertifiable"]
    assert {r["kind"] for r in blamed} == {"turn_end"}
    assert {r["plugin"] for r in blamed} == set(certify.registered("turn_end"))
    assert all("RuntimeError" in r["why"] and "boom" in r["why"] for r in blamed)
    assert {r["kind"] for r in report["certified"]} == {"comm_pattern"}


def test_a_worker_that_dies_is_reported_without_losing_the_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(certify, "_issue_kind_worker", dies_for_turn_end)
    report = certify.issue_all(KINDS, out=tmp_path, jobs=2)
    blamed = [r for r in report["uncertifiable"] if r["kind"] == "turn_end"]
    assert blamed and all("died" in r["why"] and "may not be the one" in r["why"] for r in blamed)
    # every plugin is either certified or named as unfinished: none is lost, none is reported twice
    seen = [(r["kind"], r["plugin"]) for key in ("certified", "uncertifiable") for r in report[key]]
    assert sorted(seen) == sorted((k, p) for k in KINDS for p in certify.registered(k))


def test_a_worker_that_hangs_is_cut_off_with_a_reason(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(certify, "_issue_kind_worker", hangs_for_turn_end)
    started = time.monotonic()
    # The hung kind comes first: its wait is the whole timeout, and the other kind, running meanwhile, has had that long
    # (and the timeout again) to start, import and certify, so a loaded machine does not make the timeout blame it.
    report = certify.issue_all(KINDS[::-1], out=tmp_path, jobs=2, kind_timeout=8)
    assert time.monotonic() - started < 120
    blamed = [r for r in report["uncertifiable"] if r["kind"] == "turn_end"]
    assert blamed and all("did not finish within 8 seconds" in r["why"] for r in blamed)
    assert {r["kind"] for r in report["certified"]} == {"comm_pattern"}


def test_a_kind_whose_plugins_cannot_be_listed_is_still_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # kills: registered() raising inside the error handler and aborting the whole report
    def broken(kind_name: str) -> list[str]:
        raise KeyError(kind_name)

    monkeypatch.setattr(certify, "registered", broken)
    assert certify._plugins_of("turn_end") == ["*"]


def test_the_command_fails_when_a_worker_dies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(certify, "_issue_kind_worker", dies_for_turn_end)
    argv = ["certify-all", "--kind", "comm_pattern", "--kind", "turn_end", "--jobs", "2", "--out", str(tmp_path)]
    assert validate.main(argv) == 1


def test_the_command_passes_when_every_kind_is_certified(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["certify-all", "--kind", "comm_pattern", "--kind", "turn_end", "--jobs", "2", "--out", str(tmp_path)]
    assert validate.main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["certified"]


def test_certifying_nothing_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        certify,
        "issue_all",
        lambda *a, **k: {"certified": [], "failed": [], "unchecked": [], "uncertifiable": [], "skipped": []},
    )
    assert validate.main(["certify-all", "--out", str(tmp_path)]) == 1
    # a changed-files run that skips every plugin is right to certify nothing
    listing = tmp_path / "changed.txt"
    listing.write_text("docs/guide.md\n", encoding="utf-8")
    assert validate.main(["certify-all", "--changed", str(listing), "--out", str(tmp_path)]) == 0


def test_a_kind_with_no_plugin_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(certify, "registered", lambda kind_name: [])
    report = certify.issue_all(["turn_end"], out=tmp_path)
    assert report["certified"] == []
    assert [(r["kind"], r["plugin"]) for r in report["uncertifiable"]] == [("turn_end", "*")]
    assert validate.main(["certify-all", "--kind", "turn_end", "--out", str(tmp_path)]) == 1


def test_a_kind_filter_that_matches_nothing_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        validate.main(["certify-all", "--kind", "no_such_kind", "--out", str(tmp_path)])
    assert stop.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    with pytest.raises(ValueError, match="no_such_kind"):
        certify.issue_all(["no_such_kind"], out=tmp_path)


@pytest.mark.parametrize("jobs", ["0", "-2", "many"])
def test_jobs_below_one_is_refused(jobs: str, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stop:
        validate.main(["certify-all", "--kind", "turn_end", "--jobs", jobs, "--out", str(tmp_path)])
    assert stop.value.code == 2
    with pytest.raises(ValueError, match="at least 1"):
        certify.issue_all(["turn_end"], out=tmp_path, jobs=0)
