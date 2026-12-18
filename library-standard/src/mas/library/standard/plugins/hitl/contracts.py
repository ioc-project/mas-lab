#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Default HITL / UserIO contract plugins (registry + unattended auto-resolve)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from mas.runtime.boundary.apis import Api
from mas.runtime.boundary.hitl.registry import HitlResolverRegistry, get_hitl_resolver_registry
from mas.runtime.boundary.host_doors import api_for
from mas.runtime.contracts.user_communication_contract import HITLContract, UserIOContract


def _resolve_registry(registry: HitlResolverRegistry | None) -> HitlResolverRegistry:
    if registry is not None:
        return registry
    return get_hitl_resolver_registry()


class RegistryHitlContract:
    """Put the question to a person through the host's ``hitl.ask`` door and block until it is resolved or times out."""

    USES = frozenset({"hitl.ask"})

    def __init__(self, registry: HitlResolverRegistry | None = None, *, apis: Api | None = None) -> None:
        self._registry = _resolve_registry(registry)
        self._apis = apis if apis is not None else api_for("hitl_contract", self, "registry")

    def request_approval(
        self,
        *,
        question: str,
        session_id: str,
        requesting_user_id: str,
        agent_id: str,
        correlation_id: int,
        question_type: str,
        choices: list[str],
        context_data: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        answer = self._apis.hitl.ask(
            question=question,
            session_id=session_id,
            agent_id=agent_id,
            correlation_id=correlation_id,
            question_type=question_type,
            choices=choices,
            context_data=context_data,
            timeout=timeout,
            registry=self._registry,
        )
        return {"choice": answer["choice"], "steering": answer["steering"], "question": question, "resolved": True}


class AutoResolveHitlContract:
    """HITLContract for unattended runs: answer at once, through the host's ``hitl.answer_by_itself`` door."""

    USES = frozenset({"hitl.answer_by_itself"})

    def __init__(self, decision: str = "approve", *, apis: Api | None = None) -> None:
        self.decision = decision
        self._apis = apis if apis is not None else api_for("hitl_contract", self, "auto_resolve")

    def request_approval(
        self,
        *,
        question: str,
        session_id: str,
        requesting_user_id: str,
        agent_id: str,
        correlation_id: int,
        question_type: str,
        choices: list[str],
        context_data: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        answer = self._apis.hitl.answer_by_itself(
            decision=self.decision,
            question=question,
            session_id=session_id,
            agent_id=agent_id,
            correlation_id=correlation_id,
        )
        return {"choice": answer["choice"], "steering": answer["steering"], "question": question, "resolved": True}


class RegistryUserIOContract:
    """Fire-and-forget user update on HitlResolverRegistry."""

    def __init__(self, registry: HitlResolverRegistry | None = None) -> None:
        self._registry = _resolve_registry(registry)

    def send_progress_update(
        self,
        *,
        message: str,
        session_id: str,
        agent_id: str,
        correlation_id: int,
        requesting_user_id: str,
        involved_agents: list[str],
        metadata: dict[str, Any],
    ) -> None:
        self._registry.register_user_update(
            session_id=session_id,
            agent_id=agent_id,
            correlation_id=correlation_id,
            message=message,
            user_name=requesting_user_id,
            involved_agents=list(involved_agents),
            metadata=deepcopy(metadata),
        )


# Protocols are runtime-owned; re-exported so callers can import one module.
__all__ = [
    "HITLContract",
    "UserIOContract",
    "RegistryHitlContract",
    "RegistryUserIOContract",
    "AutoResolveHitlContract",
]
