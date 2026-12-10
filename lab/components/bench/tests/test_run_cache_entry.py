#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run-cache entry is reused whole or replaced whole, through the real batch loop with a fake runner."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.lab.benchmark.schedule.run_batch import execute, run_mas_benchmark
from scaling_support import FIXTURE, isolate_lab_env


def _lab(tmp_path: Path, *, scenarios: tuple[str, ...] = ("a",), max_attempts: int = 1, name: str = "entry") -> Path:
    lab = tmp_path / ("lab" if name == "entry" else f"lab-{name}")
    lab.mkdir()
    shutil.copy(FIXTURE / "agent.yaml", lab / "agent.yaml")
    shutil.copytree(FIXTURE / "infra", lab / "infra")
    (lab / "config.yaml").write_text("infra_refs:\n  - ./infra/loopback.yaml\n", encoding="utf-8")
    (lab / "dataset.yaml").write_text(
        "apiVersion: lab/v1\nkind: Dataset\nmetadata: {name: d, version: '1'}\n"
        "spec:\n  items:\n    - id: 1\n      inputs: {user: hello}\n",
        encoding="utf-8",
    )
    rows = "".join(f"    - id: {sid}\n      overlays: {{logic: [], control: [], infra: []}}\n" for sid in scenarios)
    (lab / "experiment.yaml").write_text(
        f"experiment:\n  name: {name}\n  default_infra: loopback\n"
        "  models: {main: gpt-4o-mini}\n"
        "  application: {manifest: ./agent.yaml}\n"
        f"  scenarios:\n{rows}"
        "  dataset: {path: ./dataset.yaml}\n  run: {n_runs: 1}\n"
        "  schedule: {parallel_scenarios: 2, pause_between_runs: 0}\n"
        f"  retry: {{params: {{max_attempts: {max_attempts}, backoff_s: 0}}}}\n",
        encoding="utf-8",
    )
    return lab


class _Runner:
    """Writes one event naming the call, answers ``answers[n]`` (``None`` = an error)."""

    def __init__(self, *answers: str | None, delay: float = 0.0) -> None:
        self.answers = list(answers)
        self.calls = 0
        self.delay = delay

    def __call__(self, ctx):
        import time

        n = self.calls
        self.calls += 1
        traces = Path(ctx.output_dir) / "traces"
        traces.mkdir(parents=True, exist_ok=True)
        (traces / "events.jsonl").write_text(json.dumps({"call": n}) + "\n", encoding="utf-8")
        (traces / "otel_sdk_spans.jsonl").write_text(json.dumps({"span": n}) + "\n", encoding="utf-8")
        time.sleep(self.delay)
        answer = self.answers[min(n, len(self.answers) - 1)]
        if answer is None:
            return SimpleNamespace(content=f"boom {n}", status="error", metadata={})
        return SimpleNamespace(content=answer, status="ok", metadata={})


def _run(lab: Path, tmp_path: Path, runner: _Runner, monkeypatch, *, force: bool = False, out: str = "out") -> bool:
    monkeypatch.setattr(execute, "invoke_runner", runner)
    monkeypatch.chdir(lab)
    return asyncio.run(
        run_mas_benchmark(
            lab / "experiment.yaml",
            force=force,
            progress=False,
            output_dir=tmp_path / out,
            trace_cache_dir=tmp_path / "cache",
        )
    )


def _entries(tmp_path: Path) -> list[Path]:
    return sorted(p for p in (tmp_path / "cache").iterdir() if p.name != "streams")  # streams: the live channel


def _snapshot(entry: Path) -> dict[str, tuple[bytes, int]]:
    """What an entry (or run folder) holds, without the refs of the run folders that use it."""
    files = [p for p in sorted(entry.rglob("*")) if p.is_file() and p.relative_to(entry).parts[0] != "refs"]
    return {str(p.relative_to(entry)): (p.read_bytes(), p.stat().st_mtime_ns) for p in files}


def _run_folder(tmp_path: Path, scenario: str = "a", out: str = "out") -> Path:
    return tmp_path / out / scenario / "item1" / "r1"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch) -> None:
    isolate_lab_env(monkeypatch, tmp_path)
    from mas.runtime import registry as plugin_registry

    monkeypatch.setattr(plugin_registry, "_instance", None)


def test_a_forced_run_replaces_the_whole_entry(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("first"), monkeypatch)
    (entry,) = _entries(tmp_path)
    (entry / "stray.txt").write_text("from the first run", encoding="utf-8")

    assert _run(lab, tmp_path, _Runner("second"), monkeypatch, force=True)
    assert _entries(tmp_path) == [entry]
    assert not (entry / "stray.txt").exists()  # nothing of the first entry survives
    assert json.loads((entry / "result.json").read_text())["output"] == "second"
    assert (entry / "traces" / "events.jsonl").read_text().strip() == json.dumps({"call": 0})
    folder = _run_folder(tmp_path)
    assert json.loads((folder / "result.json").read_text())["output"] == "second"
    assert (folder / "traces").resolve() == (entry / "traces").resolve()


def test_a_forced_run_that_fails_after_retries_replaces_the_entry_with_its_failure(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path, max_attempts=2)
    assert _run(lab, tmp_path, _Runner("first"), monkeypatch)
    (entry,) = _entries(tmp_path)
    (entry / "stray.txt").write_text("from the first run", encoding="utf-8")

    runner = _Runner(None, None)
    assert not _run(lab, tmp_path, runner, monkeypatch, force=True)
    assert runner.calls == 2
    assert _entries(tmp_path) == [entry]
    assert not (entry / "stray.txt").exists()  # the old entry was deleted when the run started
    result = json.loads((entry / "result.json").read_text())
    assert (result["status"], result["attempts"], result["output"]) == ("error", 2, "boom 1")
    # only the last attempt's events and spans: the retry started from an empty entry
    assert (entry / "traces" / "events.jsonl").read_text().strip() == json.dumps({"call": 1})
    assert (entry / "traces" / "otel_sdk_spans.jsonl").read_text().strip() == json.dumps({"span": 1})
    folder = _run_folder(tmp_path)
    assert json.loads((folder / "result.json").read_text())["status"] == "error"
    assert (folder / "traces").resolve() == (entry / "traces").resolve()

    # A failed entry is not a hit: the next run without --force runs again.
    again = _Runner("third")
    assert _run(lab, tmp_path, again, monkeypatch)
    assert again.calls == 1
    assert json.loads((entry / "result.json").read_text())["output"] == "third"


def test_a_cache_hit_writes_nothing_in_the_entry(tmp_path: Path, monkeypatch) -> None:
    lab = _lab(tmp_path)
    assert _run(lab, tmp_path, _Runner("first"), monkeypatch)
    (entry,) = _entries(tmp_path)
    before = _snapshot(entry)
    runner = _Runner("never")
    assert _run(lab, tmp_path, runner, monkeypatch)
    assert runner.calls == 0
    assert _snapshot(entry) == before
    assert _entries(tmp_path) == [entry]


@pytest.mark.parametrize("force", [False, True])
def test_two_runs_of_one_hash_in_a_batch_share_one_build(tmp_path: Path, monkeypatch, force: bool) -> None:
    lab = _lab(tmp_path, scenarios=("a", "b"))  # same config: one hash for both scenarios
    runner = _Runner("only", delay=0.2)
    assert _run(lab, tmp_path, runner, monkeypatch, force=force)
    assert runner.calls == 1  # the second waited for the first and reused its entry
    (entry,) = _entries(tmp_path)
    for scenario in ("a", "b"):
        folder = _run_folder(tmp_path, scenario)
        assert (folder / "traces").resolve() == (entry / "traces").resolve()
        assert json.loads((folder / "result.json").read_text())["output"] == "only"


def test_two_experiments_share_an_entry_and_each_keeps_its_own_run_info(tmp_path: Path, monkeypatch) -> None:
    assert _run(_lab(tmp_path), tmp_path, _Runner("built"), monkeypatch)
    (entry,) = _entries(tmp_path)
    before = _snapshot(entry)
    other = _Runner("never")
    assert _run(_lab(tmp_path, name="other"), tmp_path, other, monkeypatch, out="out-other")
    assert other.calls == 0  # same inputs, same hash: the second experiment reuses the entry
    assert _snapshot(entry) == before  # and writes nothing in it

    # The entry says what was run, never which experiment used it.
    assert not (entry / "run_info.json").exists()
    run = json.loads((entry / "run.json").read_text())
    assert run["run_hash"] == entry.name
    assert run["mas"]["mas_ref"].endswith("agent.yaml")
    assert not {"experiment", "scenario", "referenced_at"} & set(run)

    # Each run folder says which experiment row used the entry, as a file of its own.
    for out, name in (("out", "entry"), ("out-other", "other")):
        info_path = _run_folder(tmp_path, out=out) / "run_info.json"
        assert info_path.is_file() and not info_path.is_symlink()
        info = json.loads(info_path.read_text())
        assert (info["experiment"], info["scenario"], info["status"]) == (name, "a", "ok")
        assert info["run_hash"] == entry.name and "source" not in info


def test_a_failed_run_still_says_what_was_run(tmp_path: Path, monkeypatch) -> None:
    assert not _run(_lab(tmp_path), tmp_path, _Runner(None), monkeypatch)
    (entry,) = _entries(tmp_path)
    assert json.loads((entry / "run.json").read_text())["run_hash"] == entry.name
    info = json.loads((_run_folder(tmp_path) / "run_info.json").read_text())
    assert info["status"] == "error"
