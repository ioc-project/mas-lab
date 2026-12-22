#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Ingress error recovery plugins: classify an engine ERROR and map it to a governance action.

Shared by the ``retry_on_error`` and ``backtrack_on_error`` plugins (a plugin does not import a plugin).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

from mas.runtime.contracts.governance import IngressGovDecision, IngressIntentView
from mas.runtime.schema.governance import GovernanceAction


class ErrorRecoveryAction(str, Enum):
    """Plugin-level decision before kernel governance mapping."""

    ALLOW = "ALLOW"  # append τ → surface finish_reason=error to operator
    RETRY = "RETRY"
    EXIT = "EXIT"  # non-recoverable — boundary error, stop workflow
    SKIP = "SKIP"  # synthetic success path (ingress SKIP)
    BACKTRACK = "BACKTRACK"


@dataclass(frozen=True)
class IngressErrorContext:
    response_kind: str
    error_text: str
    retry_count: int
    max_retries: int
    failure_class: str = ""
    failure_code: str = ""


@dataclass(frozen=True)
class ErrorRecoveryDecision:
    action: ErrorRecoveryAction
    boundary_code: str = "INGRESS_ERROR_EXIT"
    recoverable: bool = False
    message: str = ""
    chain: Literal["stop", "continue"] = "stop"


class ErrorRecoveryPlugin(Protocol):
    """Classify engine ERROR text and recommend ingress governance action."""

    plugin_id: str

    def decide(self, ctx: IngressErrorContext) -> ErrorRecoveryDecision: ...


def map_recovery_to_governance(decision: ErrorRecoveryDecision) -> GovernanceAction:
    if decision.action == ErrorRecoveryAction.RETRY:
        return GovernanceAction.RETRY
    if decision.action == ErrorRecoveryAction.EXIT:
        return GovernanceAction.BLOCK
    if decision.action == ErrorRecoveryAction.SKIP:
        return GovernanceAction.SKIP
    if decision.action == ErrorRecoveryAction.BACKTRACK:
        return GovernanceAction.BACKTRACK
    return GovernanceAction.ALLOW


def ingress_decision(plugin: ErrorRecoveryPlugin, intent: IngressIntentView) -> IngressGovDecision:
    """The ingress verdict of a plugin that classifies errors: what its ``decide`` says, as a governance action."""
    decision = plugin.decide(
        IngressErrorContext(
            response_kind=intent.response_kind,
            error_text=intent.error_text,
            retry_count=intent.retry_count,
            max_retries=intent.max_retries,
            failure_class=intent.failure_class,
            failure_code=intent.failure_code,
        )
    )
    return IngressGovDecision(
        action=map_recovery_to_governance(decision),
        boundary_code=decision.boundary_code,
        message=decision.message,
        recoverable=decision.recoverable,
        chain=decision.chain,
    )
