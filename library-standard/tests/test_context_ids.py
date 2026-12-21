#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Context ids: a delegation opens a context for the peer, every other send keeps the sender's.

The two properties are proved over a grid of names: the same quadruple always gives the same context (continuity),
and two different quadruples never give the same one (isolation).
"""

from __future__ import annotations

import itertools

from hypothesis import given
from hypothesis import strategies as st
from mas.library.standard.lib.comm.context import mint_context, outgoing_context
from mas.runtime.boundary.agentcomm.protocol import bound_context, bound_session, current_context

NAMES = ("", "a", "b", "ab", "a\x1fb", "b\x1f", "x/y", "ctx-1", " a", "é")


def test_the_same_names_give_the_same_context_and_different_names_give_different_ones() -> None:
    grid = list(itertools.product(NAMES, repeat=4))
    minted = {names: mint_context(*names) for names in grid}
    assert all(mint_context(*names) == context for names, context in minted.items())
    assert len(set(minted.values())) == len(grid), "two quadruples of names gave one context"


@given(st.tuples(*[st.text(max_size=12)] * 4), st.tuples(*[st.text(max_size=12)] * 4))
def test_two_quadruples_are_two_contexts_whatever_the_names(first: tuple, second: tuple) -> None:
    assert (mint_context(*first) == mint_context(*second)) == (first == second)


def test_a_delegation_mints_and_the_other_intents_keep_the_context_of_the_turn() -> None:
    assert current_context() == ""
    assert outgoing_context("", "a", "b", "task") == mint_context("", "", "a", "b")
    assert outgoing_context("", "a", "b", "") == mint_context("", "", "a", "b")
    with bound_context("ctx-9"):
        assert outgoing_context("", "a", "b", "task") == mint_context("ctx-9", "", "a", "b")
        for intent in ("ask", "inform", "publish"):
            assert outgoing_context("", "a", "b", intent) == "ctx-9"
    assert current_context() == ""


def test_a_context_the_caller_set_stays() -> None:
    assert outgoing_context("mine", "a", "b", "task") == "mine"


def test_a_send_without_a_sender_mints_nothing() -> None:
    assert outgoing_context("", "", "b", "task") == ""


def test_the_same_session_carries_on_and_two_sessions_never_share_a_context() -> None:
    with bound_session("run-1"):
        first = outgoing_context("", "a", "b", "task")
        again = outgoing_context("", "a", "b", "task")
        with bound_context("ctx-9"):
            inside = outgoing_context("", "a", "b", "task")
    with bound_session("run-2"):
        second = outgoing_context("", "a", "b", "task")
        with bound_context("ctx-9"):
            inside_second = outgoing_context("", "a", "b", "task")
    assert first == again == mint_context("", "run-1", "a", "b")
    assert first != second
    assert inside == mint_context("ctx-9", "run-1", "a", "b")
    assert inside != inside_second, "the same parent context in two sessions reached one context"
