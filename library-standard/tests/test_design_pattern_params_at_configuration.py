#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A deterministic pattern refuses params it cannot run with when the kernel is configured, not on the first message."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel


def _config(pattern: str, params: dict) -> KernelConfig:
    spec = {"communication": {"peers": ["b", "c"]}, "design_pattern": {"type": pattern, "params": params}}
    return KernelConfig(pattern_plugin_id=pattern, agent_id="a", agent_spec=spec)


def test_an_unknown_param_is_refused_when_the_kernel_is_configured() -> None:
    # Kills: the check living in handle_event, so the first message raised a PLUGIN_ERROR instead.
    with pytest.raises(ValueError, match="unknown params"):
        RuntimeKernel(config=_config("deterministic_single", {"nonsense": 1}))


def test_a_role_that_names_no_peer_is_refused_when_the_kernel_is_configured() -> None:
    with pytest.raises(ValueError, match="supervisor"):
        RuntimeKernel(config=_config("deterministic_supervised", {"supervisor": "nobody"}))


def test_good_params_are_accepted() -> None:
    RuntimeKernel(config=_config("deterministic_supervised", {"supervisor": "c"}))


@pytest.mark.parametrize(
    "pattern", ["react", "cot", "introspection", "plan_execute", "single_pass", "tree_of_thoughts"]
)
def test_a_pattern_that_reads_no_param_refuses_any_when_the_spec_asks(pattern: str) -> None:
    # Kills: a model-driven pattern accepting a param nothing reads once strict_params is on.
    with pytest.raises(ValueError, match="unknown params"):
        RuntimeKernel(config=_config(pattern, {"nonsense": 1, "strict_params": True}))


@pytest.mark.parametrize(
    "pattern", ["react", "cot", "introspection", "plan_execute", "single_pass", "tree_of_thoughts"]
)
def test_a_pattern_that_never_checked_its_params_only_warns_by_default(
    pattern: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Kills: an existing spec with an ignored key failing at configuration, resume or fork.
    caplog.set_level("WARNING")
    key = f"ignored_{pattern}"
    RuntimeKernel(config=_config(pattern, {key: 1}))
    RuntimeKernel(config=_config(pattern, {key: 1}))
    warned = [r for r in caplog.records if key in r.getMessage()]
    assert len(warned) == 1  # once


def test_a_state_machine_and_a_preset_refuse_a_key_they_do_not_read() -> None:
    with pytest.raises(ValueError, match="unknown params"):
        RuntimeKernel(config=_config("state_machine", {"nonsense": 1}))
    with pytest.raises(ValueError, match="unknown params"):
        RuntimeKernel(config=_config("moderated_rounds", {"decider": "b", "nonsense": 1}))
    RuntimeKernel(config=_config("moderated_rounds", {"decider": "b", "max_rounds": 3}))
