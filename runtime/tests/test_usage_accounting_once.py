#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A model call's usage is counted once per correlation id, and an unpriced call is said so once."""

from __future__ import annotations

import logging

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.state import accounting
from mas.runtime.state.accounting import ACCOUNTING_MAP, record_usage

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_the_same_call_committed_twice_adds_its_tokens_once() -> None:
    # Kills: record_usage having no cid dedupe, so a result committed again doubled the tokens a budget reads.
    config = KernelConfig()
    record_usage(config, USAGE, cid=7)
    record_usage(config, USAGE, cid=7)
    record_usage(config, USAGE, cid=8)
    assert config.state.owned(ACCOUNTING_MAP).used("total_tokens") == 30


def test_a_call_without_a_kernel_id_is_always_counted() -> None:
    config = KernelConfig()
    record_usage(config, USAGE)
    record_usage(config, USAGE)
    assert config.state.owned(ACCOUNTING_MAP).used("total_tokens") == 30


def test_an_unpriced_call_is_warned_about_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Kills: unpriced calls silently adding nothing to cost_usd, so a max_cost_usd limit looks unused.
    monkeypatch.setattr(accounting, "_warned_unpriced", False)
    caplog.set_level(logging.WARNING)
    config = KernelConfig()
    record_usage(config, USAGE, cid=1)
    record_usage(config, USAGE, cid=2)
    assert len([r for r in caplog.records if "no known price" in r.getMessage()]) == 1
    assert config.state.owned(ACCOUNTING_MAP).used("unpriced_calls") == 2
