#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The table ``checkpoint`` of ``kernel.yaml``: it enters and leaves the status ``checkpointing`` of a session."""

from __future__ import annotations

import pytest
from mas.runtime.kernel import control
from mas.runtime.machines import spec, trace
from mas.runtime.session.state import SessionStatus

STATUSES = ("created", "active", "paused", "checkpointing", "terminated")


def test_the_table_reads_every_status_the_session_lifecycle_has() -> None:
    assert set(STATUSES) == set(spec.load("session_status").vars[0].domain) == {s.value for s in SessionStatus}
    assert control.FACTS["was"] == frozenset(STATUSES)


@pytest.mark.parametrize("was", STATUSES)
def test_a_checkpoint_enters_checkpointing_whatever_the_session_was(was: str) -> None:
    assert control.checkpoint_status("begin", was) == "checkpointing"


@pytest.mark.parametrize("was", STATUSES)
def test_a_checkpoint_that_ends_leaves_the_session_as_it_was_or_active(was: str) -> None:
    """What ``Session.checkpoint`` did by hand: a paused or terminated session stays so, any other is active."""
    by_hand = was if was in {"paused", "terminated"} else "active"
    assert control.checkpoint_status("end", was) == by_hand
    assert control.checkpoint_status("end", was) != "checkpointing"


def test_the_session_status_machine_leaves_checkpointing_to_this_table() -> None:
    """No row of ``session_status`` enters or leaves ``checkpointing``: only the kernel table does."""
    machine = spec.load("session_status")
    entered = [r for r in machine.rules if "checkpointing" in str(r.set)]
    assert entered == []


def test_the_row_that_fires_is_observed() -> None:
    seen: list[dict] = []
    trace.set_trace(True, seen.append)
    try:
        control.checkpoint_status("begin", "active")
        control.checkpoint_status("end", "paused")
    finally:
        trace.set_trace(None)
    rows = [e for e in seen if e.get("machine") == "kernel"]
    assert [(e["input"], e["row"]) for e in rows] == [("checkpoint", "checkpoint.1"), ("checkpoint", "checkpoint.2")]
