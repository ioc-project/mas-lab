#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Repeat-aware error recovery that requests session-level rollback."""

from __future__ import annotations

from dataclasses import dataclass, field

from mas.library.standard.lib.governance.error_recovery import (
    ErrorRecoveryAction,
    ErrorRecoveryDecision,
    IngressErrorContext,
    ingress_decision,
)
from mas.runtime.contracts.governance import IngressGovDecision, IngressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.reliability.tables import step
from mas.runtime.state.fields import PluginState, Stateful, state_field


@dataclass
class BacktrackOnErrorState(PluginState):
    """Repeat signature and count that decide when to request a rollback."""

    last_signature: str = state_field("")
    repeat_count: int = state_field(0)


@dataclass
class BacktrackOnErrorPlugin(Stateful):
    """Retry a repeated engine error until its signature reaches a threshold."""

    repeat_threshold: int = 2
    plugin_id: str = "backtrack_on_error@v1"
    state: BacktrackOnErrorState = field(default_factory=BacktrackOnErrorState, init=False, repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.repeat_threshold, int)
            or isinstance(self.repeat_threshold, bool)
            or self.repeat_threshold < 1
        ):
            raise ValueError("repeat_threshold must be an integer >= 1")

    def decide(self, ctx: IngressErrorContext) -> ErrorRecoveryDecision:
        """Retry first failures and request rollback after repeated identical errors."""
        signature = ctx.error_text
        if ctx.retry_count == 0 or signature != self.state.last_signature:
            self.state.last_signature = signature
            self.state.repeat_count = 1
        else:
            self.state.repeat_count += 1

        _, out = step(
            "recovery",
            "idle",
            "repeated",
            ctx.max_retries - ctx.retry_count,
            self.state.repeat_count,
            self.repeat_threshold,
        )
        if out == "backtrack":
            return ErrorRecoveryDecision(action=ErrorRecoveryAction.BACKTRACK, recoverable=True, message=ctx.error_text)
        action = ErrorRecoveryAction.RETRY if out == "retry" else ErrorRecoveryAction.ALLOW
        return ErrorRecoveryDecision(action=action, recoverable=True)

    def evaluate_ingress(self, intent: IngressIntentView, *, config: KernelConfig) -> IngressGovDecision:
        return ingress_decision(self, intent)
