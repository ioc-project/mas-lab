# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Files a run writes must not carry the user name or the machine layout of whoever ran it.

The end-to-end test runs tutorial 3's experiment offline (loopback model) and reads every file the run
wrote: the run output folder, the trace cache, the state folder (``last-run.json``) and the controller
folder (``daemon.log``). No file may hold the temp folder, the home folder or ``/Users/``. A path that a
reader opens is written relative to the file that holds it, and read back with one resolver
(``mas.lab.paths.resolve_trace_path`` for the ``trace_path`` column of ``results.csv``).
"""

from __future__ import annotations

import csv
import json
import shutil
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_openai import FakeOpenAI, text
from mas.lab.benchmark.cache.trace_store import write_run_info
from mas.lab.benchmark.metadata import BenchmarkMetadata, BenchmarkStatus
from mas.lab.benchmark.run_manager.manager import BenchmarkRunManager
from mas.lab.benchmark.run_manager.pointer import last_run_write_path
from mas.lab.benchmark.schedule.run_batch.prepare import build_scenario_overlay_refs, extract_mas_provenance
from mas.lab.paths import read_results_rows, recorded_path, resolve_recorded_path, resolve_trace_path
from tutorial_support import T03, run_cli, tutorial_copy


def _manifest(folder: Path) -> Path:
    folder.mkdir(parents=True)
    path = folder / "mas.yaml"
    path.write_text("kind: MAS\nmetadata:\n  name: demo\n  version: '2'\n")
    return path


def test_recorded_path_forms(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    assert recorded_path(ws / "a" / "mas.yaml", base=ws) == "a/mas.yaml"
    assert recorded_path(tmp_path / "home" / "work" / "mas.yaml", base=ws) == "~/work/mas.yaml"
    assert recorded_path("rel/mas.yaml") == "rel/mas.yaml"
    assert recorded_path("") == ""
    assert resolve_recorded_path("~/work/mas.yaml") == tmp_path / "home" / "work" / "mas.yaml"
    assert resolve_recorded_path("a/mas.yaml", base=ws) == ws / "a" / "mas.yaml"


def test_two_files_with_one_name_outside_everything_stay_apart(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    one = recorded_path(_manifest(tmp_path / "a" / "x"), base=tmp_path / "ws")
    two = recorded_path(_manifest(tmp_path / "b" / "x"), base=tmp_path / "ws")
    assert one != two
    assert one.startswith("mas.yaml#") and str(tmp_path) not in one + two
    assert recorded_path("/mas.yaml", base=tmp_path / "ws").startswith("mas.yaml#")


def test_provenance_and_overlay_refs_hold_no_host_path(tmp_path, monkeypatch):
    """The real provenance code, with a manifest and overlays that sit outside any workspace."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    manifest = _manifest(tmp_path / "private-user" / "app")
    overlays = tmp_path / "private-user" / "overlays"
    overlays.mkdir()
    (overlays / "cot.yaml").write_text("kind: Overlay\n")
    experiment_yaml = tmp_path / "private-user" / "experiment.yaml"
    experiment_yaml.write_text("name: e\n")
    scenario = SimpleNamespace(overlays=SimpleNamespace(flattened=lambda: [{"ref": "overlays/cot.yaml"}]))
    loaded = SimpleNamespace(
        exp=SimpleNamespace(mas=SimpleNamespace(manifest=str(manifest)), get_scenario=lambda _sid: scenario),
        experiment_yaml=experiment_yaml,
        configs_dir=None,
    )
    app, version, mas_ref = extract_mas_provenance(loaded)
    refs = build_scenario_overlay_refs(loaded, ["cot"])
    assert (app, version) == ("demo", "2")
    for shown in (mas_ref, refs["cot"]):
        assert str(tmp_path) not in shown and not shown.startswith("/")
    assert mas_ref.startswith("mas.yaml#") and refs["cot"].startswith("cot.yaml#")

    cache, out = tmp_path / "cache" / "abc", tmp_path / "out"
    out.mkdir()
    write_run_info(
        cache, out, "abc", "exp", "s1", 1, 0, app=app, app_version=version, mas_ref=mas_ref, overlay_ref=refs["cot"]
    )
    info = (cache / "run_info.json").read_text()
    assert str(tmp_path) not in info
    assert json.loads(info)["mas"]["overlay_ref"] == refs["cot"]


def test_metadata_file_holds_no_host_path_and_reads_back(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ws = tmp_path / "ws"
    (ws / "exps").mkdir(parents=True)
    (ws / "config.yaml").write_text("{}\n")
    experiment = ws / "exps" / "experiment.yaml"
    experiment.write_text("name: e\n")
    run_dir = tmp_path / "home" / ".local" / "share" / "mas" / "labs" / "e"
    meta = BenchmarkMetadata.create_new("e", "", str(experiment), 1, run_dir)
    meta.status = BenchmarkStatus.RUNNING
    meta.to_yaml(run_dir / "metadata.yaml")
    assert str(tmp_path) not in (run_dir / "metadata.yaml").read_text()
    monkeypatch.chdir(ws)
    back = BenchmarkMetadata.from_yaml(run_dir / "metadata.yaml")
    assert Path(back.run_dir) == run_dir
    assert Path(back.results_file) == run_dir / "results.csv"
    assert Path(back.plots_dir) == run_dir / "plots"
    assert Path(back.experiment_yaml_path) == experiment.resolve()


@pytest.fixture
def own_controller():
    """A controller of this test's own (the session's one keeps the secret store of the first workspace it served)."""
    own = Path(tempfile.mkdtemp(prefix="mas-portable-", dir="/tmp"))
    env = {
        "MAS_CONTROLLER_SOCKET": str(own / "c.sock"),
        "MAS_CONTROLLER_DIR": str(own),
        "MAS_CONTROLLER_PID": str(own / "c.pid"),
        "MAS_CONTROLLER_LOG": str(own / "daemon.log"),
    }
    try:
        yield own, env
    finally:
        run_cli(["mas-lab", "control", "stop"], extra_env=env)
        shutil.rmtree(own, ignore_errors=True)


def test_a_lab_run_writes_no_host_path(tmp_path, own_controller):
    """Run tutorial 3 offline, then search every file the run wrote for a host path."""
    controller_dir, controller_env = own_controller
    work = tutorial_copy(T03, tmp_path)
    with FakeOpenAI(lambda _b: text("An answer.")) as fake:
        r = run_cli(
            ["mas-lab", "benchmark", "run", "experiment.yaml", "--no-progress"],
            cwd=work,
            timeout=300,
            extra_env={
                **fake.env(),
                "XDG_DATA_HOME": str(tmp_path / "data"),
                "XDG_CACHE_HOME": str(tmp_path / "cache"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
                **controller_env,
            },
        )
    assert r.returncode == 0, r.stdout + r.stderr
    lab_dir = next((tmp_path / "data" / "mas" / "labs").glob("*"))
    piped = run_cli(
        ["mas-lab", "benchmark", "pipeline", "run", "pipelines/analysis.yaml", "-o", str(lab_dir)],
        cwd=work,
        timeout=300,
        extra_env={
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            **controller_env,
        },
    )
    assert piped.returncode == 0, piped.stdout + piped.stderr
    needles = {str(tmp_path), str(tmp_path.resolve()), str(Path.home()), "/Users/"}
    roots = [tmp_path / name for name in ("data", "cache", "state")] + [controller_dir]
    scanned = [p for root in roots if root.is_dir() for p in root.rglob("*") if p.is_file() and not p.is_socket()]
    names = {p.name for p in scanned}
    assert {"metadata.yaml", "run_info.json", "results.csv", "last-run.json", "daemon.log"} <= names
    assert {"trajectories.jsonl", "trace_stats.csv"} & names, "the pipeline wrote its outputs"
    leaks = {
        p.name if p.name == "daemon.log" else str(p.relative_to(tmp_path)): needle
        for p in scanned
        for needle in needles
        if needle in p.read_text(errors="replace")
    }
    assert not leaks, leaks

    results = next(p for p in scanned if p.name == "results.csv")
    rows = read_results_rows(results)
    assert rows and all(Path(row["trace_path"]).is_file() for row in rows)
    raw = list(csv.DictReader(results.open(newline="")))
    assert all(not Path(row["trace_path"]).is_absolute() for row in raw)
    assert all(
        resolve_trace_path(row["trace_path"], results.parent) == Path(back["trace_path"])
        for row, back in zip(raw, rows, strict=True)
    )


def test_show_last_follows_the_pointer_without_a_host_path(tmp_path, monkeypatch):
    for name in ("XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "config.yaml").write_text("{}\n")
    monkeypatch.chdir(ws)
    manager = BenchmarkRunManager()
    experiment = ws / "experiment.yaml"
    experiment.write_text("name: e\n")
    plain = tmp_path / "plain"
    plain.mkdir()
    for folder, run_dir in ((ws, ws / "out"), (plain, plain / "out")):
        monkeypatch.chdir(folder)
        meta = BenchmarkMetadata.create_new("e", "", str(experiment), 1, run_dir)
        meta.to_yaml(run_dir / "metadata.yaml")
        manager.record_last_run(meta, run_dir)
        assert str(tmp_path) not in last_run_write_path().read_text()
        found = manager.get_last_run()
        assert found is not None and found[1] == run_dir


def test_an_exported_bundle_holds_no_host_path_and_imports_with_working_trace_paths(tmp_path, own_controller):
    """Export a run, search the unpacked bundle for host paths, import it elsewhere, read its traces."""
    work = tutorial_copy(T03, tmp_path)
    env = {
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        **own_controller[1],
    }
    with FakeOpenAI(lambda _b: text("An answer.")) as fake:
        ran = run_cli(
            ["mas-lab", "benchmark", "run", "experiment.yaml", "--no-progress"],
            cwd=work,
            timeout=300,
            extra_env={**fake.env(), **env},
        )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    metadata = next((tmp_path / "data" / "mas" / "labs").rglob("metadata.yaml"))
    bench_id = metadata.read_text().split("benchmark_id:")[1].split()[0]

    bundle = tmp_path / "bundle.tar.gz"
    exported = run_cli(["mas-lab", "benchmark", "export", bench_id, "-o", str(bundle)], cwd=work, extra_env=env)
    assert exported.returncode == 0, exported.stdout + exported.stderr
    unpacked = tmp_path / "unpacked"
    with tarfile.open(bundle) as archive:
        members = archive.getmembers()
        archive.extractall(unpacked, members=[m for m in members if m.isfile() or m.isdir()], filter="data")
    needles = {str(tmp_path), str(tmp_path.resolve()), str(Path.home()), "/Users/"}
    assert {(m.uname, m.gname) for m in members} == {("", "")}, "the bundle names no user"
    links = [m.linkname for m in members if m.issym() or m.islnk()]
    assert links and not [t for t in links if t.startswith("/") or any(n in t for n in needles)], links
    leaks = {
        str(p.relative_to(unpacked)): needle
        for p in unpacked.rglob("*")
        # `source/` holds the user's own files, copied as they wrote them
        if p.is_file() and not p.is_symlink() and "source" not in p.relative_to(unpacked).parts[:1]
        for needle in needles
        if needle in p.read_text(errors="replace")
    }
    assert not leaks, leaks
    assert (unpacked / "MANIFEST.json").is_file()

    restored, cache = tmp_path / "restored", tmp_path / "restored-cache"
    imported = run_cli(
        ["mas-lab", "benchmark", "import", str(bundle), "--output-dir", str(restored), "--trace-cache", str(cache)],
        cwd=work,
        extra_env=env,
    )
    assert imported.returncode == 0, imported.stdout + imported.stderr
    rows = read_results_rows(restored / "results.csv")
    assert rows and all(Path(row["trace_path"]).is_file() for row in rows)
    assert all(Path(row["trace_path"]).is_relative_to(cache.resolve()) for row in rows)
    restored_experiment = Path(BenchmarkMetadata.from_yaml(restored / "metadata.yaml").experiment_yaml_path)
    assert restored_experiment.is_file() and restored_experiment.is_relative_to(restored.resolve())


def test_a_cached_step_output_names_its_files_relative_to_the_run_and_reads_them_back(tmp_path):
    from mas.lab.benchmark.pipeline import StepOutput
    from mas.lab.benchmark.pipeline.cache import CacheManager

    out = tmp_path / "run"
    (out / "plots").mkdir(parents=True)
    plot = out / "plots" / "a.svg"
    plot.write_text("<svg/>")
    elsewhere = tmp_path / "cache" / "events.jsonl"
    elsewhere.parent.mkdir()
    elsewhere.write_text("{}\n")
    cache = CacheManager(out / ".cache")
    output = StepOutput(
        data={"plot": str(plot), "events": elsewhere, "nested": {"all": [str(elsewhere)]}, "n": 3, "text": "/api/x"},
        files=[plot],
        metadata={"output_file": str(plot)},
    )
    cache.save_output("step", output)
    saved = (out / ".cache" / "step" / "output.json").read_text()
    assert str(tmp_path) not in saved
    back = cache.load_output("step")
    assert back.data == output.data and back.files == [plot.resolve()] and back.metadata == output.metadata


def test_an_experiment_outside_the_workspace_and_home_is_kept_in_the_run_folder(tmp_path, monkeypatch):
    """No portable spelling exists for it, so the run folder carries a copy that `from_yaml` finds again."""
    from mas.lab.benchmark.schedule.metadata import register_mas_run

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "elsewhere" / "exp"
    folder.mkdir(parents=True)
    (folder / "experiment.yaml").write_text("name: e\ndataset: dataset.yaml\n")
    (folder / "dataset.yaml").write_text("items: []\n")
    run_dir = tmp_path / "out"
    monkeypatch.chdir(tmp_path)

    register_mas_run(run_dir, folder / "experiment.yaml", SimpleNamespace(name="e", description=""))

    assert str(tmp_path) not in (run_dir / "metadata.yaml").read_text()
    back = BenchmarkMetadata.from_yaml(run_dir / "metadata.yaml")
    copy = Path(back.experiment_yaml_path)
    assert copy.is_relative_to(run_dir) and copy.read_text() == (folder / "experiment.yaml").read_text()
    assert (copy.parent / "dataset.yaml").is_file()
    # a second registration (a resume) reads the same copy back
    again = register_mas_run(run_dir, folder / "experiment.yaml", SimpleNamespace(name="e", description=""))
    assert Path(again.experiment_yaml_path) == copy
