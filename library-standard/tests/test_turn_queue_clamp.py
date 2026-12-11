#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An index past the end of the queue: refused when asked for, the tail when chosen from a stale view."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.comm.turn_queue import TurnInputQueue


def _texts(q: TurnInputQueue) -> list[str]:
    return [i.text for i in q.pending("s", agent_id="a")]


def test_an_index_past_the_end_is_refused_by_default() -> None:
    q = TurnInputQueue()
    with pytest.raises(ValueError, match="out of range"):
        q.enqueue("s", "x", source="peer", at=3, agent_id="a")


def test_an_index_past_the_end_is_the_tail_when_clamped() -> None:
    # kills: the host failing a message because the worker drained the queue after the plugin looked at it
    q = TurnInputQueue()
    q.enqueue("s", "first", source="peer", agent_id="a")
    q.enqueue("s", "late", source="peer", at=9, agent_id="a", clamp=True)
    assert _texts(q) == ["first", "late"]


def test_clamping_leaves_a_valid_index_and_a_negative_one_alone() -> None:
    q = TurnInputQueue()
    q.enqueue("s", "a", source="peer", agent_id="a")
    q.enqueue("s", "b", source="peer", at=0, agent_id="a", clamp=True)
    assert _texts(q) == ["b", "a"]
    with pytest.raises(ValueError, match="out of range"):
        q.enqueue("s", "c", source="peer", at=-1, agent_id="a", clamp=True)
