#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Run settings are held per job: two jobs in one process never see each other's."""

from __future__ import annotations

import asyncio

from mas.runtime import settings


def teardown_function() -> None:
    settings.install_default(None)


def test_from_host_keeps_only_run_keys_with_a_value():
    host = {"MAS_LLM_RPM": "30", "MAS_CTL_MODEL": "m", "MAS_LLM_CACHE": " ", "PATH": "/bin", "MAS_HOME": "/x"}
    assert settings.from_host(host) == {"MAS_LLM_RPM": "30", "MAS_CTL_MODEL": "m"}


def test_the_default_applies_outside_a_job_and_a_job_replaces_it():
    settings.install_default({"MAS_LLM_RPM": "10"})
    assert settings.get("MAS_LLM_RPM") == "10" and settings.get("MAS_LLM_CACHE", "none") == "none"
    with settings.using({"MAS_LLM_CACHE": "/c", "PATH": "dropped"}):
        assert settings.snapshot() == {"MAS_LLM_CACHE": "/c"}
    with settings.using(None):
        assert settings.get("MAS_LLM_RPM") == "10"
    assert settings.get("MAS_LLM_RPM") == "10"


def test_two_concurrent_jobs_keep_their_own_settings():
    async def job(model: str) -> str:
        with settings.using({"MAS_CTL_MODEL": model}):
            await asyncio.sleep(0.01)
            return settings.get("MAS_CTL_MODEL")

    async def both() -> list[str]:
        return await asyncio.gather(job("gpt-4o"), job("gemma"))

    assert asyncio.run(both()) == ["gpt-4o", "gemma"]
