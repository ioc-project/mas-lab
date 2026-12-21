#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Configuration mistakes must fail loudly instead of running something else."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_run_hash_changes_with_infra():
    from mas.lab.benchmark.cache.trace_store import compute_run_hash

    args = ({"agents": []}, {"inputs": {"user": "Q"}}, "i", 0, {})
    a = compute_run_hash(*args, infra_info={"llm_proxy": {"mappings": {"m": "a"}}})
    b = compute_run_hash(*args, infra_info={"llm_proxy": {"mappings": {"m": "b"}}})
    assert a != b


def test_dataset_is_required(tmp_path: Path):
    from mas.lab.benchmark.schedule.run_batch.load import _load_dataset_items

    with pytest.raises(ValueError, match="no dataset"):
        _load_dataset_items(SimpleNamespace(dataset=None))
    with pytest.raises(FileNotFoundError):
        _load_dataset_items(SimpleNamespace(dataset=str(tmp_path / "missing.yaml")))


def test_missing_scenario_config_is_an_error(tmp_path: Path):
    from mas.lab.benchmark.schedule.run_batch.prepare import preload_scenario_configs

    scenario = SimpleNamespace(overlays=SimpleNamespace(flattened=lambda: ["baseline"]))
    exp = SimpleNamespace(
        get_scenario=lambda _sid: scenario,
        mas=SimpleNamespace(manifest=tmp_path / "missing-mas.yaml"),
    )
    loaded = SimpleNamespace(exp=exp, configs_dir=None, experiment_yaml=tmp_path / "e.yaml", scenario_ids=["baseline"])
    with pytest.raises(FileNotFoundError, match="scenario 'baseline'"):
        preload_scenario_configs(loaded)


def test_two_jobs_with_the_same_service_env_key_each_see_their_own_value(tmp_path: Path):
    import json
    import threading
    import time

    from mas.ctl.service.env import exported_env, job_exports
    from mas.lab.benchmark.service_manager import ServiceManager

    def bundle(name: str) -> Path:
        out = tmp_path / name
        out.mkdir()
        code = (
            f"import json,os,time; json.dump(os.environ.get('SVC_KEY'), open({str(out / 'seen.json')!r}, 'w'));"
            " time.sleep(30)"
        )
        path = out / "services.yaml"
        path.write_text(
            "spec:\n  services:\n    svc:\n      backend: process\n"
            f"      command: [{sys.executable!r}, -c, {code!r}]\n      env: {{SVC_KEY: {name}}}\n",
            encoding="utf-8",
        )
        return path

    barrier = threading.Barrier(2)
    exported: dict[str, str | None] = {}
    seen: dict[str, str | None] = {}

    def job(name: str) -> None:
        mgr = ServiceManager(bundle(name), {"output_dir": str(tmp_path / name)})
        with job_exports():
            assert mgr.start("svc")
            barrier.wait()  # both services are up at the same time
            try:
                exported[name] = exported_env().get("SVC_KEY")
                out = tmp_path / name / "seen.json"
                for _ in range(300):
                    if out.exists() and out.read_text():
                        break
                    time.sleep(0.02)
                seen[name] = json.loads(out.read_text())
            finally:
                mgr.stop("svc")

    threads = [threading.Thread(target=job, args=(n,)) for n in ("one", "two")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert exported == {"one": "one", "two": "two"}
    assert seen == {"one": "one", "two": "two"}
    assert exported_env().get("SVC_KEY") is None


def test_service_env_unknown_placeholder_is_an_error(tmp_path: Path):
    from mas.lab.benchmark.service_manager import ServiceDef, ServiceManager

    mgr = ServiceManager(tmp_path / "none.yaml", template_vars={"output_dir": "/o"})
    with pytest.raises(ValueError, match="unknown placeholder"):
        mgr._resolve_env(ServiceDef(name="x", env={"K": "{nope}/x"}))
