#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bounded retry with exponential backoff; auth, TLS and spec errors are final.

A run that failed with the ``fatal`` failure class (a governance plugin ended it: a budget blown, a loop with no
end) is not retried either, unless the lab sets ``retry_fatal: true``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from mas.lab.benchmark.execution.retry import lab_run_error_is_retryable, retry_after_seconds
from mas.lab.benchmark.execution.roles import AttemptRecord, RetryDecision, reject_unknown_keys
from mas.runtime.reliability.classes import FailureClass

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_S = 2.0
MAX_DELAY_S = 24 * 3600.0
"""No wait is longer than a day, whatever the backoff or the endpoint's hint."""


class NativeRetrier:
    plugin_id = "native"
    # the settings it takes: the testkit holds each to its contract
    PARAMS = frozenset({"max_attempts", "backoff_s", "retry_fatal"})

    def __init__(self) -> None:
        self.max_attempts = DEFAULT_MAX_ATTEMPTS
        self.backoff_s = DEFAULT_BACKOFF_S
        self.retry_fatal = False

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        reject_unknown_keys(params, set(self.PARAMS), plugin_id=self.plugin_id)
        attempts = params.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise ValueError("retry.max_attempts must be an integer >= 1 (total tries, the first included)")
        backoff = params.get("backoff_s", DEFAULT_BACKOFF_S)
        if (
            isinstance(backoff, bool)
            or not isinstance(backoff, (int, float))
            or not math.isfinite(backoff)
            or backoff < 0
        ):
            raise ValueError("retry.backoff_s must be a finite number >= 0")
        retry_fatal = params.get("retry_fatal", False)
        if not isinstance(retry_fatal, bool):
            raise ValueError("retry.retry_fatal must be true or false")
        self.max_attempts = attempts
        self.backoff_s = float(backoff)
        self.retry_fatal = retry_fatal

    def decide(self, history: Sequence[AttemptRecord]) -> RetryDecision:
        if not history:
            return RetryDecision(False, 0.0, "no attempt yet")
        last = history[-1]
        if last.status != "error":
            return RetryDecision(False, 0.0, "complete")
        if last.failure_class == FailureClass.FATAL.value and not self.retry_fatal:
            return RetryDecision(False, 0.0, "not retried: fatal failure (retry_fatal is off)")
        if last.fatal or not lab_run_error_is_retryable(last.error, status=last.status):
            return RetryDecision(False, 0.0, "not retryable")
        if len(history) >= self.max_attempts:
            return RetryDecision(False, 0.0, f"{self.max_attempts} attempts spent")
        delay = self.backoff_s * (2.0 ** min(len(history) - 1, 64))
        hinted = retry_after_seconds(last.error)
        if hinted is not None:
            delay = max(delay, hinted)
        delay = delay if math.isfinite(delay) else MAX_DELAY_S
        return RetryDecision(True, min(max(delay, 0.0), MAX_DELAY_S), "transient failure")
