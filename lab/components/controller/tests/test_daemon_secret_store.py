#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The controller daemon serves the one store it started with and refuses a job that names another."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def store(tmp_path: Path) -> Path:
    from mas.ctl.secrets import write_file_secret

    path = tmp_path / "flag-store"
    write_file_secret(path, "openai", "from-the-flag-store")
    return path


def test_daemon_main_installs_the_store_of_its_flags(store: Path, tmp_path: Path) -> None:
    code = f"""
import json
import mas.lab.controller.daemon as d
from mas.runtime.secrets import SecretRef, current_resolver
class _Stop(Exception):
    pass
def _api(_workspace):
    print(json.dumps(current_resolver().reveal(SecretRef(name="openai"))))
    raise _Stop
d.ControllerAPI = _api
try:
    d.main(["--no-http", "--socket", {str(tmp_path / "c.sock")!r}, "--secrets-dir", {str(store)!r}])
except _Stop:
    pass
"""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": os.environ.get("PYTHONPATH", "")}
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == "from-the-flag-store"


def test_a_job_for_another_store_is_refused(store: Path, tmp_path: Path) -> None:
    from mas.lab.controller.registry import WorkerRegistry
    from mas.lab.controller.workers import WorkerRunner, run_benchmark_worker
    from mas.lab.secret_host import SecretHostSettings

    own = SecretHostSettings(directory=str(store))
    own.install_process()
    other = {"experiment_yaml": str(tmp_path / "x.yaml"), "secrets": {"directory": str(tmp_path / "other")}}
    registry = WorkerRegistry()
    with pytest.raises(ValueError, match="restart the controller"):
        run_benchmark_worker(registry, WorkerRunner(registry), other)
    assert own.args() == ["--secret-store", "file", "--secrets-dir", str(store)]


def test_the_lab_store_settings_carry_the_entries_to_generate(tmp_path: Path) -> None:
    from mas.ctl.secrets import GenerateEntry
    from mas.lab.secret_host import SecretHostSettings
    from mas.runtime.secrets import SecretRef, current_resolver, set_process_resolver

    entry = GenerateEntry("member-key", "ed25519-seed")
    settings = SecretHostSettings("file", str(tmp_path / "store"), False, (entry,))
    again = SecretHostSettings.from_payload(settings.to_payload())
    assert again.generate == (entry,)
    before = current_resolver()
    try:
        again.install_process()
        assert current_resolver().describe(SecretRef(name="member-key")).present
        assert not current_resolver().describe(SecretRef(name="other")).present
    finally:
        set_process_resolver(before)


def test_a_job_that_asks_for_other_generated_secrets_than_the_daemon_made_is_refused(tmp_path: Path) -> None:
    from mas.ctl.secrets import GenerateEntry
    from mas.lab.secret_host import SecretHostSettings, refuse_other_store
    from mas.runtime.secrets import current_resolver, set_process_resolver

    store = str(tmp_path / "store")
    a, b = GenerateEntry("a", "ed25519-seed"), GenerateEntry("b", "ed25519-seed")
    other_type = GenerateEntry("a", "random-bytes", {"bytes": 4, "encoding": "hex"})
    before = current_resolver()
    try:
        SecretHostSettings("file", store, False, (a,)).install_process()
        refuse_other_store(SecretHostSettings("file", store, False, (a,)).to_payload())
        for job in ((a, b), (other_type,)):
            with pytest.raises(ValueError, match="restart the controller"):
                refuse_other_store(SecretHostSettings("file", store, False, job).to_payload())
    finally:
        set_process_resolver(before)
