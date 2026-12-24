#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest
from mas.library.standard.lib.llm_scheduler import SchedulerPolicy
from mas.runtime import settings


@pytest.fixture(autouse=True)
def _clear():
    settings.install_default(None)
    yield
    settings.install_default(None)


def test_entry_point_reads_the_environment_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.ctl.env import install_run_settings

    monkeypatch.setenv("MAS_LLM_MAX_IN_FLIGHT", "2")
    monkeypatch.setenv("MAS_LLM_RPM", "10")
    install_run_settings()
    pol = SchedulerPolicy.from_params({"max_in_flight": 8, "rpm": 1})
    assert (pol.max_in_flight, pol.requests_per_minute) == (2, 10.0)


def test_mas_ctl_entry_installs_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner
    from mas.ctl.cli.main import app

    monkeypatch.setenv("MAS_LLM_MAX_IN_FLIGHT", "5")
    CliRunner().invoke(app, ["infra", "show", "--help"])
    assert settings.get("MAS_LLM_MAX_IN_FLIGHT") == "5"


def test_two_jobs_get_their_own_scheduler_and_cache(tmp_path) -> None:
    """Two jobs in one process, each under its own settings, never see each other's pacing or cache path."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from mas.library.standard.lib.llm.cache import resolve_cache_path

    barrier = Barrier(2)

    def job(name: str, flight: str) -> tuple[int, str]:
        values = {"MAS_LLM_MAX_IN_FLIGHT": flight, "MAS_LLM_CACHE": str(tmp_path / f"{name}.json")}
        with settings.using(values):
            barrier.wait(timeout=10)  # both jobs are inside their settings at once
            pol = SchedulerPolicy.from_params({})
            return pol.max_in_flight, resolve_cache_path().name

    with ThreadPoolExecutor(2) as pool:
        gpt, gemma = pool.submit(job, "gpt", "3"), pool.submit(job, "gemma", "7")
        assert gpt.result() == (3, "gpt.json")
        assert gemma.result() == (7, "gemma.json")


def test_a_dotenv_adds_to_the_settings_and_the_shell_wins(tmp_path) -> None:
    from mas.ctl.env import load_dotenv

    settings.install_default({"MAS_LLM_RPM": "30"})
    env_file = tmp_path / ".env"
    env_file.write_text("MAS_LLM_RPM=1\nMAS_LLM_MAX_IN_FLIGHT=5\nOPENAI_API_KEY=sk-x\n", encoding="utf-8")
    assert load_dotenv(explicit=env_file) is not None
    assert settings.snapshot() == {"MAS_LLM_RPM": "30", "MAS_LLM_MAX_IN_FLIGHT": "5"}
