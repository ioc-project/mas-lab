#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``retries`` is the number of extra tries; ``max_attempts`` is the total."""

from __future__ import annotations

from mas.library.standard.lib.retry.policy import RetryPolicy


def test_retry_policy_retries_means_extra_tries() -> None:
    assert RetryPolicy.from_mapping({"retries": 0}).max_attempts == 1
    assert RetryPolicy.from_mapping({"retries": 2}).max_attempts == 3


def test_llm_retry_policy_takes_overrides_on_top_of_the_llm_default() -> None:
    from mas.library.standard.lib.retry.policy import RetryPolicy, llm_retry_policy

    assert llm_retry_policy() == RetryPolicy.llm_default()
    assert llm_retry_policy(retries=1).max_attempts == 2
