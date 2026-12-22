#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The human answers the kernel waits for: one hold per request id, and the answer that came while paused.

One value (:class:`Holds`) and one table of operations. A hold is a value too (``HitlHold`` cannot change): giving it
a deferred answer makes a new hold. ``QProduct.hitl_holds`` reads the mapping.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, NamedTuple

from mas.runtime.kernel.store import EMPTY, FrozenDict, Op, Store
from mas.runtime.kernel.types import HitlHold

__all__ = ["HOLDS", "SCOPES", "Holds"]


class Holds(NamedTuple):
    """The pending human answers, by request id. A value: an operation returns a new one."""

    by_id: FrozenDict = EMPTY

    def __copy__(self) -> Holds:
        return self

    def __deepcopy__(self, memo: dict) -> Holds:
        return self


SCOPES = {"hitl_holds": "flow"}
FIELDS = {"hitl_holds": "by_id"}


def _set(holds: Holds, field: str, value: Any) -> tuple[Holds, None]:
    if field != "by_id":
        raise KeyError(f"holds has no field {field!r}")
    return Holds(FrozenDict(value)), None


def _open(holds: Holds, hold: HitlHold) -> tuple[Holds, None]:
    """A call or a result is held under the request id of the hold (a hold with that id is replaced)."""
    return Holds(holds.by_id.with_item(hold.request_id, hold)), None


def _release(holds: Holds, request_id: int | None = None) -> tuple[Holds, tuple[HitlHold, ...]]:
    """One hold is answered (or, with no id, every hold ends); the answer is the holds that went."""
    if request_id is None:
        return (Holds() if holds.by_id else holds), tuple(holds.by_id.values())
    gone = holds.by_id.get(request_id)
    if gone is None:
        return holds, ()
    return Holds(holds.by_id.without(request_id)), (gone,)


def _defer(holds: Holds, request_id: int, answer: dict) -> tuple[Holds, bool]:
    """A human answer came while paused: the hold keeps it (False when the id holds nothing)."""
    hold = holds.by_id.get(request_id)
    if hold is None:
        return holds, False
    return Holds(holds.by_id.with_item(request_id, replace(hold, deferred=dict(answer)))), True


def _undefer(holds: Holds, request_id: int) -> tuple[Holds, dict]:
    """The deferred answer of a hold is released, once; the answer is what it was ({} when none)."""
    hold = holds.by_id.get(request_id)
    if hold is None or not hold.deferred:
        return holds, {}
    return Holds(holds.by_id.with_item(request_id, replace(hold, deferred={}))), hold.deferred


def _ended(holds: Holds, keep: bool = False) -> tuple[Holds, None]:
    """A turn ended: the holds go, unless a pause keeps them."""
    return (holds if keep or not holds.by_id else Holds()), None


_W = frozenset
HOLDS = Store(
    "holds",
    Holds,
    {
        "set": Op(_set, _W({"by_id"}), "assign the holds (a design pattern of the first plugin API does)"),
        "open": Op(_open, _W({"by_id"}), "a human answer is asked for"),
        "release": Op(_release, _W({"by_id"}), "a hold is answered, or every hold ends"),
        "defer": Op(_defer, _W({"by_id"}), "an answer came while paused"),
        "undefer": Op(_undefer, _W({"by_id"}), "the deferred answer is released"),
        "ended": Op(_ended, _W({"by_id"}), "a turn ended"),
    },
)
step = HOLDS.step
