#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``emulation.runtime.cache``: only known values; ``disabled`` never touches the shared cache."""

from __future__ import annotations

from pathlib import Path

import pytest

from mas.lab.benchmark.schedule.run_batch.execute import run_cache_root
from mas.lab.lab.config.execution import RuntimeEmulationSpec


@pytest.mark.parametrize("value", ["content-addressed", "disabled", "forced"])
def test_known_values_are_accepted(value: str) -> None:
    assert RuntimeEmulationSpec.from_dict({"cache": value}).cache == value


def test_default_is_content_addressed() -> None:
    assert RuntimeEmulationSpec.from_dict({}).cache == "content-addressed"


@pytest.mark.parametrize("value", ["disable", "Disabled", "off", "", None, True])
def test_unknown_value_is_refused_with_the_allowed_list(value: object) -> None:
    # Kills: a typo silently enabling the cache.
    with pytest.raises(ValueError, match="content-addressed, disabled, forced"):
        RuntimeEmulationSpec.from_dict({"cache": value})


def test_disabled_uses_a_root_under_the_results_folder(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    out = tmp_path / "results"
    assert run_cache_root("disabled", out, shared) == out / ".uncached"
    assert run_cache_root("content-addressed", out, shared) == shared
    assert run_cache_root("forced", out, shared) == shared
