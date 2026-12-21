#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The calls in flight: what the kernel has sent and not had answered, and the tool call it is about to judge.

One value (:class:`Calls`) and one table of operations. A wait is one external call the kernel dispatched (a model
call, a tool call) or one human answer it asked for; the ids of the calls in flight are the ids of the waits. The rest
is the data of the calls of one model reply: the tool being judged, the declared tool call each engine id runs, the
calls queued behind a hold, the batch a pattern sent. Every field is flow state: a turn that ends puts them back,
except what a held call still needs.

``QProduct`` keeps a property per old field name (``outbound_waits``, ``pending_tool_name``, ...) so a design pattern
of the first plugin API reads and assigns them as before; the kernel names operations.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from mas.runtime.kernel.store import EMPTY, FrozenDict, Op, Store, frozen
from mas.runtime.kernel.types import InflightKind, OutboundWait, ScheduledEgress

__all__ = ["CALLS", "SCOPES", "Calls"]


class Calls(NamedTuple):
    """The calls in flight. A value: an operation returns a new one."""

    waits: tuple[OutboundWait, ...] = ()
    pending_cid: int = 0  # the call just sent (the single call of a model reply, or the last of a batch)
    tool_name: str = ""  # the tool call being judged, or just sent
    tool_args: FrozenDict = EMPTY
    by_cid: FrozenDict = EMPTY  # engine call id -> (tool name, arguments), for the calls of a batch
    slots: FrozenDict = EMPTY  # engine call id -> the declared tool call it runs
    call_id: str = ""  # the declared call about to be judged
    batch: tuple[dict, ...] = ()  # the calls a pattern sent in one reply
    queued: tuple[dict, ...] = ()  # calls of one reply still to run, one at a time

    def __copy__(self) -> Calls:
        return self

    def __deepcopy__(self, memo: dict) -> Calls:
        return self  # nothing in it can change: a snapshot may share it

    def ids(self) -> list[int]:
        """The ids of the calls in flight: those of the waits, else the call just sent."""
        if self.waits:
            return [w.correlation_id for w in self.waits]
        return [self.pending_cid] if self.pending_cid > 0 else []

    def is_waiting(self, correlation_id: int) -> bool:
        if correlation_id <= 0:
            return False
        return any(w.correlation_id == correlation_id for w in self.waits) or correlation_id == self.pending_cid

    def has(self, kind: InflightKind | None = None) -> bool:
        """Is a call (of this kind, if given) in flight?"""
        if not self.waits and self.pending_cid > 0:
            return kind in (None, "MODEL")
        if kind is None:
            return bool(self.waits) or self.pending_cid > 0
        return any(w.kind == kind for w in self.waits)

    def op_of(self, correlation_id: int) -> str:
        """The operation the wait of this id names (``"NONE"`` when there is none)."""
        return next((str(w.op) for w in self.waits if w.correlation_id == correlation_id), "NONE")


#: The scope of each field, under the name the product state gives it (see ``state.QProduct``).
SCOPES = {
    "outbound_waits": "flow",
    "pending_engine_correlation_id": "flow",
    "pending_tool_name": "flow",
    "pending_tool_args": "flow",
    "pending_tools_by_cid": "flow",
    "call_slots": "flow",
    "pending_call_id": "flow",
    "parallel_tool_batch": "flow",
    "queued_tools": "flow",
}
#: The old name of each field, and the field of ``Calls`` it is.
FIELDS = {
    "outbound_waits": "waits",
    "pending_engine_correlation_id": "pending_cid",
    "pending_tool_name": "tool_name",
    "pending_tool_args": "tool_args",
    "pending_tools_by_cid": "by_cid",
    "call_slots": "slots",
    "pending_call_id": "call_id",
    "parallel_tool_batch": "batch",
    "queued_tools": "queued",
}
_ALL = frozenset(Calls._fields)


def _set(calls: Calls, field: str, value: Any) -> tuple[Calls, None]:
    if field not in _ALL:
        raise KeyError(f"calls has no field {field!r}")
    return calls._replace(**{field: frozen(value)}), None


def _register(calls: Calls, cid: int, kind: InflightKind, op: ScheduledEgress | str = "NONE") -> tuple[Calls, None]:
    """A call is in flight (a wait with this id replaces the one it had)."""
    if cid <= 0:
        return calls, None
    wait = OutboundWait(correlation_id=cid, kind=kind, op=op)
    for index, existing in enumerate(calls.waits):
        if existing.correlation_id == cid:
            return calls._replace(waits=(*calls.waits[:index], wait, *calls.waits[index + 1 :])), None
    return calls._replace(waits=(*calls.waits, wait)), None


def _dismiss(calls: Calls, cid: int) -> tuple[Calls, None]:
    """The call is answered: its wait goes, and it is no longer the call just sent."""
    if cid <= 0:
        return calls, None
    waits = tuple(w for w in calls.waits if w.correlation_id != cid)
    return calls._replace(waits=waits, pending_cid=0 if calls.pending_cid == cid else calls.pending_cid), None


def _clear_waits(calls: Calls) -> tuple[Calls, None]:
    return calls._replace(waits=(), pending_cid=0), None


def _sent(
    calls: Calls, cid: int, kind: InflightKind, op: ScheduledEgress | str, call_id: str = ""
) -> tuple[Calls, None]:
    """A call leaves: its wait, the declared call it runs (if any), and it is the call just sent."""
    calls, _ = _register(calls, cid, kind, op)
    if call_id:
        calls = calls._replace(slots=calls.slots.with_item(cid, call_id))
    return calls._replace(pending_cid=cid), None


def _bind(calls: Calls, cid: int, name: str, args: dict) -> tuple[Calls, None]:
    """The tool call an engine id runs."""
    return calls._replace(by_cid=calls.by_cid.with_item(cid, (name, dict(args)))), None


def _unbind(calls: Calls, cid: int) -> tuple[Calls, tuple[str, dict] | None]:
    """The tool call this id ran is no longer tracked; the answer is what it was."""
    return calls._replace(by_cid=calls.by_cid.without(cid)), calls.by_cid.get(cid)


def _forget(calls: Calls, cid: int) -> tuple[Calls, None]:
    """A call is answered by the kernel (interrupted, retried): neither its tool call nor its slot is tracked."""
    return calls._replace(by_cid=calls.by_cid.without(cid), slots=calls.slots.without(cid)), None


def _take_slot(calls: Calls, cid: int) -> tuple[Calls, str]:
    """A retried call keeps its declared slot: the slot of the id becomes the declared call about to be judged."""
    slot = calls.slots.get(cid, "")
    return calls._replace(slots=calls.slots.without(cid), call_id=slot), slot


def _forget_batch(calls: Calls) -> tuple[Calls, None]:
    """The calls of the reply are all answered (or none started): no engine id is bound to a tool call."""
    return calls._replace(by_cid=EMPTY, slots=EMPTY), None


def _pending_tool(calls: Calls, name: str, args: dict) -> tuple[Calls, None]:
    return calls._replace(tool_name=name, tool_args=FrozenDict(args)), None


def _take_call_id(calls: Calls) -> tuple[Calls, str]:
    """The declared call about to be judged is taken by the chokepoint (it must not leak to the next call)."""
    return calls._replace(call_id=""), calls.call_id


def _queue(calls: Calls, items: list[dict] | tuple[dict, ...]) -> tuple[Calls, None]:
    return calls._replace(queued=tuple(dict(i) for i in items)), None


def _queue_pop(calls: Calls) -> tuple[Calls, dict | None]:
    """The next call of the queue (None when it is empty)."""
    if not calls.queued:
        return calls, None
    return calls._replace(queued=calls.queued[1:]), calls.queued[0]


def _queue_clear(calls: Calls) -> tuple[Calls, None]:
    return (calls._replace(queued=()) if calls.queued else calls), None


def _ended(calls: Calls, held: tuple[tuple[int, str], ...] = ()) -> tuple[Calls, None]:
    """A turn ended: nothing in flight survives it. What a held call still needs does: the calls queued behind it,
    the tool calls its siblings ran, and a wait for each human answer (``held``: request id, the call it holds)."""
    waits = tuple(OutboundWait(correlation_id=rid, kind="HITL", op=schedule) for rid, schedule in held)
    if not held:
        return Calls(), None
    return Calls(waits=waits, by_cid=calls.by_cid, slots=calls.slots, queued=calls.queued), None


_W = frozenset
CALLS = Store(
    "calls",
    Calls,
    {
        "set": Op(_set, _W(Calls._fields), "assign one field (a design pattern of the first plugin API does)"),
        "register": Op(_register, _W({"waits"}), "a call is in flight"),
        "dismiss": Op(_dismiss, _W({"waits", "pending_cid"}), "a call is answered"),
        "clear_waits": Op(_clear_waits, _W({"waits", "pending_cid"}), "no call is in flight"),
        "sent": Op(_sent, _W({"waits", "slots", "pending_cid"}), "a call leaves"),
        "bind": Op(_bind, _W({"by_cid"}), "the tool call an engine id runs"),
        "unbind": Op(_unbind, _W({"by_cid"}), "forget it"),
        "forget": Op(_forget, _W({"by_cid", "slots"}), "forget the tool call and the slot of an id"),
        "take_slot": Op(_take_slot, _W({"slots", "call_id"}), "a retried call keeps its declared slot"),
        "forget_batch": Op(_forget_batch, _W({"by_cid", "slots"}), "the calls of the reply are answered"),
        "pending_tool": Op(_pending_tool, _W({"tool_name", "tool_args"}), "the tool call being judged"),
        "take_call_id": Op(_take_call_id, _W({"call_id"}), "the chokepoint takes the declared call"),
        "queue": Op(_queue, _W({"queued"}), "calls to run one at a time"),
        "queue_pop": Op(_queue_pop, _W({"queued"}), "the next queued call"),
        "queue_clear": Op(_queue_clear, _W({"queued"}), "the queue ends"),
        "ended": Op(_ended, _W(Calls._fields), "a turn ended"),
    },
)
step = CALLS.step
