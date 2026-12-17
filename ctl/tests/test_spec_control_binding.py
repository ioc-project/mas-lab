#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.control`` is checked by the agent schema (the retry policy and breaker fragments)."""

from __future__ import annotations

import pytest
from mas.ctl.validate import validate_data


def _agent(control: dict) -> dict:
    spec = {"description": "d", "control": control}
    return {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "a"}, "spec": spec}


@pytest.mark.parametrize(
    "control",
    [
        {"retry": {"llm": {"max_attempts": 9}, "tools": {"max_attempts": 1}}},
        {"retry": {"llm": {"retries": 0}}},
        {"retry": {"llm": {"max_backoff_s": None}}},
        {"circuit_breaker": {"failure_threshold": 2, "enabled": False}},
        {"circuit_breaker": None},
    ],
)
def test_a_valid_control_block_passes(control: dict) -> None:
    assert validate_data(_agent(control), kind="agent", resolve_refs=False).ok


@pytest.mark.parametrize(
    "control",
    [
        {"retry": {"llm": {}, "http": {}}},
        {"retry": 3},
        {"retry": {"llm": {"max_attempts": 0}}},
        {"retry": {"llm": {"retries": -1}}},
        {"retry": {"llm": {"retries": 1, "max_attempts": 2}}},
        {"retry": {"llm": {"tries": 3}}},
        {"retry": {"llm": {"retry_on": ["nonsense"]}}},
        {"retry": {"llm": {"max_retry_after_s": -1}}},
        {"circuit_breaker": {"failure_threshold": 0}},
        {"circuit_breaker": {"on": ["nonsense"]}},
        {"circuit_breaker": {"reset_timeout_s": -1}},
        {"circuit_breaker": {"bogus": 1}},
    ],
)
def test_a_bad_control_block_is_refused_by_the_schema(control: dict) -> None:
    assert not validate_data(_agent(control), kind="agent", resolve_refs=False).ok
