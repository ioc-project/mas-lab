#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""M_gov — governance Mealy δ. HITL lives here only."""

from __future__ import annotations

from mas.runtime.kernel.state import QProduct, ScheduledEgress
from mas.runtime.kernel.types import GovState, HitlHold  # noqa: F401  (GovState: part of this module's API)


def gov_is_hitl_pending(q: QProduct) -> bool:
    return bool(q.holds.by_id)


def gov_first_hold_id(q: QProduct) -> int:
    """The oldest pending request id, 0 when nothing is held."""
    return min(q.holds.by_id, default=0)


def gov_enter_hitl_pending(
    q: QProduct,
    *,
    request_id: int,
    pending_schedule: ScheduledEgress,
    question_type: str = "CONFIRM",
    tool_name: str = "",
    tool_arguments: dict | None = None,
    ingress_return: dict | None = None,
    call_id: str = "",
) -> None:
    """Add one hold under ``request_id``; holds that are already pending stay as they are."""
    q.peer("hold_opened")
    hold = HitlHold(
        request_id=request_id,
        pending_schedule=pending_schedule,
        question_type=question_type,
        tool_name=tool_name,
        tool_arguments=dict(tool_arguments or {}),
        ingress_return=dict(ingress_return or {}),
        call_id=call_id,
    )
    q.apply("holds", "open", hold=hold)
    q.apply("calls", "register", cid=request_id, kind="HITL", op=pending_schedule)


def gov_clear_hitl(q: QProduct, request_id: int | None = None) -> None:
    """Drop one hold, or every hold when no id is given. Governance leaves HITL_PENDING with the last one."""
    gone = q.apply("holds", "release", request_id=request_id)
    for rid in [request_id] if request_id is not None else [hold.request_id for hold in gone]:
        q.apply("calls", "dismiss", cid=rid)
    q.peer("hold_cleared", holds_left=bool(q.holds.by_id))


def gov_on_hitl_schedule(q: QProduct) -> None:
    q.peer("hold_scheduled", holds_left=bool(q.holds.by_id))


def gov_on_egress_allowed(q: QProduct) -> None:
    q.peer("gov_allowed")


def gov_on_idle(q: QProduct) -> None:
    q.peer("gov_idle")


def gov_on_error(q: QProduct) -> None:
    q.peer("gov_error")
