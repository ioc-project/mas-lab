#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Spec-driven retry settings (engine I/O). The circuit breaker is a layer plugin."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from mas.runtime.driver.executors.clock import jitter
from mas.runtime.reliability.classes import FailureClass


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to re-issue the same HTTP/tool call (infra layer)."""

    max_attempts: int = 4
    backoff_s: float = 0.5
    backoff_multiplier: float = 2.0
    jitter: bool = True
    retry_on: tuple[FailureClass, ...] = (
        FailureClass.TRANSIENT,
        FailureClass.UNAVAILABLE,
    )
    require_idempotent: bool = False
    max_backoff_s: float | None = None
    honor_retry_after: bool = True
    max_retry_after_s: float = 60.0

    def delay_for(self, attempt: int) -> float:
        """Sleep before attempt ``attempt`` (0-based, after the first failure)."""
        delay = max(0.0, self.backoff_s) * (self.backoff_multiplier ** max(0, attempt))
        if self.max_backoff_s is not None:
            delay = min(delay, max(0.0, self.max_backoff_s))
        if self.jitter and delay > 0:
            delay = jitter(delay)
        return delay

    def allows(self, failure_class: FailureClass, *, idempotent: bool) -> bool:
        if failure_class not in self.retry_on:
            return False
        if self.require_idempotent and not idempotent:
            return False
        return True

    def to_mapping(self) -> dict[str, Any]:
        out = {
            "max_attempts": self.max_attempts,
            "backoff_s": self.backoff_s,
            "backoff_multiplier": self.backoff_multiplier,
            "jitter": self.jitter,
            "retry_on": [item.value for item in self.retry_on],
            "require_idempotent": self.require_idempotent,
        }
        if self.max_backoff_s is not None:
            out["max_backoff_s"] = self.max_backoff_s
        out["honor_retry_after"] = self.honor_retry_after
        out["max_retry_after_s"] = self.max_retry_after_s
        return out

    @classmethod
    def llm_default(cls) -> RetryPolicy:
        """Chat completions: retry dropped sockets, 429/5xx, and connect-refused."""
        return cls(
            retry_on=(FailureClass.TRANSIENT, FailureClass.UNAVAILABLE),
        )

    @classmethod
    def tools_default(cls) -> RetryPolicy:
        return cls(
            max_attempts=2,
            retry_on=(FailureClass.TRANSIENT, FailureClass.UNAVAILABLE),
            require_idempotent=True,
        )

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None, *, default: RetryPolicy | None = None) -> RetryPolicy:
        """The policy ``raw`` describes over ``default``. The shape (keys, types, ranges, ``retries`` xor
        ``max_attempts``) is the ``retry-policy`` schema's."""
        base = default or cls()
        if raw is None:
            return base

        def pick(key: str) -> Any:
            value = raw.get(key)
            return getattr(base, key) if value is None else value

        return cls(
            max_attempts=raw["retries"] + 1 if "retries" in raw else pick("max_attempts"),
            backoff_s=float(pick("backoff_s")),
            backoff_multiplier=float(pick("backoff_multiplier")),
            jitter=pick("jitter"),
            retry_on=tuple(FailureClass(item) for item in raw["retry_on"]) if raw.get("retry_on") else base.retry_on,
            require_idempotent=pick("require_idempotent"),
            max_backoff_s=None if pick("max_backoff_s") is None else float(pick("max_backoff_s")),
            honor_retry_after=pick("honor_retry_after"),
            max_retry_after_s=float(pick("max_retry_after_s")),
        )


def llm_retry_policy(**overrides: Any) -> RetryPolicy:
    """RetryPolicy for live LLM HTTP."""
    policy = RetryPolicy.llm_default()
    if overrides:
        policy = RetryPolicy.from_mapping(overrides, default=policy)
    return policy
