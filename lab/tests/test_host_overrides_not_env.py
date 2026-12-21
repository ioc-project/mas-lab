#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A host hands overrides over explicitly; library code neither reads nor writes the environment."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from mas.ctl.workspace.config import bind_infra_refs, bound_infra_refs
from mas.lab.benchmark.engine import BenchmarkRunOptions
from mas.lab.benchmark.host_overrides import apply, capture
from mas.lab.benchmark.schedule.run_batch.execute import _infra_refs_for_scenario
from mas.lab.benchmark.schedule.run_batch.prepare import extra_overlays_for_scenario
from mas.lab.controller.jobs import run_spec_with_demo_ui as _run_spec_with_demo_ui
from mas.runtime import settings


def test_worker_spec_sets_no_environment_variable() -> None:
    before = dict(os.environ)
    live = _run_spec_with_demo_ui(
        {
            "experiment_yaml": "x.yaml",
            "demo_ui_ingest_url": "http://u/api",
            "demo_ui_ref": {"a": 1},
            "query": "q",
            "infra_refs": ["a", "b"],
            "scenario_infra_refs": {"s": ["c"]},
            "cwd": "/w",
        }
    )
    assert dict(os.environ) == before
    assert live["workspace_infra_refs"] == ["a", "b"]
    assert live["llm_cache_path"] == str(Path("/w/infra/.cache/eval.llm-cache.json"))
    assert live["progress"] is False


def test_worker_spec_infra_refs_cases() -> None:
    assert _run_spec_with_demo_ui({"experiment_yaml": "x"})["workspace_infra_refs"] == []
    assert "workspace_infra_refs" not in _run_spec_with_demo_ui({"experiment_yaml": "x", "keep_process_infra": True})


def test_options_carry_demo_ui() -> None:
    opts = BenchmarkRunOptions.from_spec(
        {
            "demo_ui_ingest_url": "http://u/api",
            "scenario_overlays": {"s": ["o"]},
            "scenario_infra_refs": {"s": ["i"]},
            "workspace_infra_refs": [],
            "llm_cache_path": "/c.json",
        }
    )
    assert opts.demo_ui == {
        "ingest_url": "http://u/api",
        "scenario_overlays": {"s": ["o"]},
        "scenario_infra_refs": {"s": ["i"]},
        "llm_cache_path": "/c.json",
        "workspace_infra_refs": [],
    }
    assert BenchmarkRunOptions.from_spec({}).demo_ui is None


def test_scenario_mappings_are_explicit() -> None:
    assert extra_overlays_for_scenario("S1", {"s1": [" o1 ", ""]}) == ["o1"]
    assert extra_overlays_for_scenario("S1", None) == []
    prepared = SimpleNamespace(infra_refs=["base"], scenario_infra_refs={"S1": ["x", "y"]})
    assert _infra_refs_for_scenario("S1", prepared) == ["x", "y"]
    assert _infra_refs_for_scenario("S2", prepared) == ["base"]


def test_capture_and_apply_round_trip_for_a_spawned_worker() -> None:
    with settings.using({"MAS_LLM_RPM": "30"}), bind_infra_refs(["r1"]):
        host = capture()

    assert host == {"settings": {"MAS_LLM_RPM": "30"}, "workspace_infra_refs": ["r1"], "llm_cache_path": None}
    assert bound_infra_refs() is None
    with apply(host):
        assert settings.get("MAS_LLM_RPM") == "30"
        assert bound_infra_refs() == ["r1"]
    assert settings.get("MAS_LLM_RPM") == ""
    assert bound_infra_refs() is None
    with apply(None):
        assert bound_infra_refs() is None


def test_run_scoped_bindings_do_not_leak_between_concurrent_runs() -> None:
    """Two runs in one process (the controller daemon) each see their own settings and bindings."""
    import threading

    seen: dict[str, tuple] = {}
    both_bound = threading.Barrier(2)

    def run(name: str) -> None:
        with bind_infra_refs([name]), settings.using({"MAS_CTL_MODEL": name}):
            both_bound.wait(timeout=5)
            seen[name] = (bound_infra_refs(), settings.get("MAS_CTL_MODEL"))
            both_bound.wait(timeout=5)

    threads = [threading.Thread(target=run, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seen == {"a": (["a"], "a"), "b": (["b"], "b")}
    assert bound_infra_refs() is None
    assert settings.get("MAS_CTL_MODEL") == ""


def test_a_job_carries_its_settings_not_the_whole_environment() -> None:
    with settings.using({"MAS_LLM_RPM": "30"}):
        host = capture()
    assert host["settings"] == {"MAS_LLM_RPM": "30"}
    assert "PATH" not in str(host)


def test_a_run_without_the_cli_environment_gives_fixtures_the_process_allowlist() -> None:
    from mas.lab.benchmark.schedule.run_batch.prepare import fixture_base_env

    assert "PATH" in fixture_base_env(None)
    assert fixture_base_env({"ONLY": "1"}) == {"ONLY": "1"}
    assert fixture_base_env({}) == {}


def test_the_bound_llm_cache_default_path_reaches_a_worker() -> None:
    from mas.library.standard.lib.llm.cache import bind_default_path, bound_default_path

    with bind_default_path("/bound/cache.json"):
        carried = capture()
    assert carried["llm_cache_path"] == "/bound/cache.json"
    assert bound_default_path() is None
    with apply(carried):
        assert bound_default_path() == "/bound/cache.json"
    assert bound_default_path() is None
