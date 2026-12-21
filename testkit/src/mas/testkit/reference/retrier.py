#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A retrier that declares its settings (max_attempts, backoff_s), so their invariants run on a plugin."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.lab.benchmark.execution.retry import lab_run_error_is_retryable
from mas.lab.benchmark.execution.roles import AttemptRecord, RetryDecision, reject_unknown_keys


class Retrier:
    """Retries a non-fatal error up to ``max_attempts`` tries with a doubling wait, capped at a minute."""

    plugin_id = "reference"
    PARAMS = frozenset({"max_attempts", "backoff_s"})

    def __init__(self) -> None:
        self.max_attempts = 3
        self.backoff_s = 1.0

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        reject_unknown_keys(params, {"max_attempts", "backoff_s"}, plugin_id=self.plugin_id)
        attempts = params.get("max_attempts", 3)
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")
        backoff = params.get("backoff_s", 1.0)
        if isinstance(backoff, bool) or not isinstance(backoff, (int, float)) or not 0 <= backoff < 3600:
            raise ValueError("backoff_s must be a finite number >= 0")
        self.max_attempts, self.backoff_s = attempts, float(backoff)

    def decide(self, history: Sequence[AttemptRecord]) -> RetryDecision:
        if not history or history[-1].status != "error" or history[-1].fatal or len(history) >= self.max_attempts:
            return RetryDecision(False, 0.0, "stop")
        if not lab_run_error_is_retryable(history[-1].error, status="error"):
            return RetryDecision(False, 0.0, "final")
        return RetryDecision(True, min(60.0, self.backoff_s * 2 ** (len(history) - 1)), "again")
