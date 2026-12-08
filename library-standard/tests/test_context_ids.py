#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Context ids: a delegation opens a context for the peer, every other send keeps the sender's."""

from __future__ import annotations

from mas.library.standard.lib.comm.context import mint_context, outgoing_context
from mas.runtime.boundary.agentcomm.protocol import bound_context, current_context


def test_a_minted_context_is_stable_and_differs_by_who_delegates_to_whom() -> None:
    assert mint_context("", "a", "d") == mint_context("", "a", "d")
    assert len({mint_context("", "b", "d"), mint_context("", "c", "d"), mint_context("", "b", "e")}) == 3
    assert mint_context("ctx-1", "b", "d") != mint_context("", "b", "d")


def test_a_delegation_mints_and_the_other_intents_keep_the_context_of_the_turn() -> None:
    assert current_context() == ""
    assert outgoing_context("", "a", "b", "task") == mint_context("", "a", "b")
    assert outgoing_context("", "a", "b", "") == mint_context("", "a", "b")
    with bound_context("ctx-9"):
        assert outgoing_context("", "a", "b", "task") == mint_context("ctx-9", "a", "b")
        for intent in ("ask", "inform", "publish"):
            assert outgoing_context("", "a", "b", intent) == "ctx-9"
    assert current_context() == ""


def test_a_context_the_caller_set_stays() -> None:
    assert outgoing_context("mine", "a", "b", "task") == "mine"


def test_a_send_without_a_sender_mints_nothing() -> None:
    assert outgoing_context("", "", "b", "task") == ""
