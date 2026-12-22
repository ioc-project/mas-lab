#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The HITL contracts reach a person, or answer for themselves, only through the host's ``hitl`` doors."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.hitl.pending import HitlResolverRegistry, PendingHitlRequest, get_hitl_resolver_registry
from mas.library.standard.plugins.hitl.contracts import AutoResolveHitlContract, RegistryHitlContract

ASK = {
    "question": "go?",
    "session_id": "s",
    "requesting_user_id": "u",
    "agent_id": "a",
    "correlation_id": 1,
    "question_type": "CONFIRM",
    "choices": ["yes", "no"],
    "context_data": {},
}


def test_a_registry_contract_puts_the_question_to_a_person_and_returns_the_answer() -> None:
    registry = HitlResolverRegistry()
    seen: list[PendingHitlRequest] = []

    def person(request: PendingHitlRequest) -> None:
        seen.append(request)
        registry.resolve(request.session_id, request.agent_id, request.correlation_id, choice="yes", steering="ok")

    registry.subscribe(person)
    answer = RegistryHitlContract(registry).request_approval(**ASK, timeout=5)
    assert answer == {"choice": "yes", "steering": "ok", "question": "go?", "resolved": True}
    assert [r.question for r in seen] == ["go?"]


def test_a_registry_contract_with_no_registry_given_uses_the_host_one() -> None:
    contract = RegistryHitlContract()
    assert contract._registry is get_hitl_resolver_registry()


def test_a_question_nobody_answers_times_out() -> None:
    with pytest.raises(TimeoutError):
        RegistryHitlContract(HitlResolverRegistry()).request_approval(**ASK, timeout=0.05)


def test_an_auto_resolve_contract_answers_by_itself() -> None:
    answer = AutoResolveHitlContract("approve").request_approval(**ASK)
    assert answer["choice"] == "approve" and answer["resolved"] is True and answer["question"] == "go?"
