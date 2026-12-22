#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The run ledger as a store: the accepted facts of the run, the id allocator and the sequence counter.

One value (:class:`Ledger`) and one table of operations. A row (:class:`RunEvent`) cannot change once it is made;
appending one returns a new ledger with the row stamped with its sequence number. Nothing is ever taken out of a
ledger, so a step that is not committed leaves no trace in the value the state held: there is no rewind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, NamedTuple

from mas.runtime.kernel.store import Op, Store

__all__ = ["LEDGER", "Ledger", "ResultOutcome", "RunEvent", "next_cid"]

ResultOutcome = Literal["answer", "failure", "refusal"]


@dataclass(frozen=True)
class RunEvent:
    """One accepted engine fact on the run log (correlation id + payload).

    The chat transcript is a copy of these rows, not a second store.
    Tool-call name and arguments live here so the copier does not read
    the engine return before governance has accepted it.
    """

    correlation_id: int
    response_kind: str
    next_step: str
    text: str = ""
    tool_name: str = ""
    tool_arguments: dict = field(default_factory=dict)
    parallel_tools: tuple[tuple[str, dict], ...] = ()
    finish_reason: str = ""
    # Opaque protocol-layer state of the completion (EngineIoReturn.provider_state).
    provider_state: dict = field(default_factory=dict)
    seq: int = 0
    # True for a row the kernel wrote for a call that did not run (skipped, blocked, blacklisted); its text is a note
    # for the model, not a reply.
    placeholder: bool = False
    # The declared tool call of the reply this row answers (``call_<reply id>_<index>`` for a batch, "" otherwise).
    call_id: str = ""
    # The engine's failure class for a call that ran and failed (``EngineIoReturn.failure_class``), "" otherwise.
    failure_class: str = ""

    @property
    def outcome(self) -> ResultOutcome:
        """What this row is as the result of a call: an answer, a failure or a refusal.

        ``failure``: the call ran (or may have run) and failed: an ``ERROR`` row, or a result with a failure class.
        ``refusal``: the call did not run, the kernel wrote the row (skipped, blocked, blacklisted).
        ``answer``: anything else.
        """
        if self.response_kind == "ERROR" or self.failure_class:
            return "failure"
        if self.placeholder:
            return "refusal"
        return "answer"

    def stamped(self, seq: int) -> RunEvent:
        """The same row with its sequence number."""
        new = object.__new__(RunEvent)
        new.__dict__.update(self.__dict__)
        object.__setattr__(new, "seq", seq)
        return new


class Ledger(NamedTuple):
    """The ordered accepted facts of the run. A value: an operation returns a new one."""

    rows: tuple[RunEvent, ...] = ()
    next_seq: int = 0  # the highest sequence number stamped so far
    allocated_high: int = 0  # the highest correlation id handed out so far

    def __copy__(self) -> Ledger:
        return self

    def __deepcopy__(self, memo: dict) -> Ledger:
        return self


def next_cid(ledger: Ledger) -> int:
    """The id the next call gets: one past the highest handed out, else one past the newest row."""
    if ledger.allocated_high > 0:
        return ledger.allocated_high + 1
    return (ledger.rows[-1].correlation_id + 1) if ledger.rows else 1


def _alloc(ledger: Ledger) -> tuple[Ledger, int]:
    cid = next_cid(ledger)
    return ledger._replace(allocated_high=cid), cid


def _append(ledger: Ledger, row: RunEvent) -> tuple[Ledger, RunEvent]:
    """The row goes at the end; ids only grow (a row with an older id is an error, as it always was)."""
    if ledger.rows and row.correlation_id < ledger.rows[-1].correlation_id:
        raise ValueError("run ledger correlation ids must be monotonic")
    seq = ledger.next_seq + 1
    row = row.stamped(seq)
    return Ledger((*ledger.rows, row), seq, max(ledger.allocated_high, row.correlation_id)), row


def _append_inflight(ledger: Ledger, row: RunEvent) -> tuple[Ledger, RunEvent]:
    """The answer to an earlier call of a batch goes in by id (one row per id)."""
    cid = row.correlation_id
    if any(r.correlation_id == cid for r in ledger.rows):
        raise ValueError("duplicate run ledger correlation id")
    seq = ledger.next_seq + 1
    row = row.stamped(seq)
    at = len(ledger.rows)
    while at > 0 and ledger.rows[at - 1].correlation_id > cid:
        at -= 1
    rows = (*ledger.rows[:at], row, *ledger.rows[at:])
    return Ledger(rows, seq, max(ledger.allocated_high, cid)), row


def _placeholder(
    ledger: Ledger,
    *,
    text: str = "",
    next_step: str = "LLM_CALL",
    cid: int | None = None,
    tool_name: str = "",
    tool_arguments: dict | None = None,
    call_id: str = "",
    response_kind: str = "TOOL_RESULT",
) -> tuple[Ledger, RunEvent]:
    """The result of a call that did not run (skipped, blocked, blacklisted, interrupted)."""
    if cid is None:
        cid = next_cid(ledger)
    row = RunEvent(
        correlation_id=cid,
        response_kind=response_kind,
        next_step=next_step,
        text=text,
        call_id=call_id,
        tool_name=tool_name,
        tool_arguments=dict(tool_arguments or {}),
        placeholder=True,
    )
    if ledger.rows and cid < ledger.rows[-1].correlation_id:
        return _append_inflight(ledger, row)
    return _append(ledger, row)


def _interrupted(
    ledger: Ledger,
    *,
    cancelled: tuple[int, ...],
    held: tuple[tuple[int, str, dict, str], ...],
    calls: dict[int, tuple[str, dict]],
    slots: dict[int, str],
    queued: tuple[dict, ...],
    still_queued: bool,
    text: str,
    not_run: str,
) -> tuple[Ledger, tuple[int, ...]]:
    """Give every call a pause, an abort or an abandoned turn interrupted its answer.

    A call without a result row makes the next model prompt invalid. The answer is an error row that says the
    outcome is unknown, never a normal result; if the real result arrives later it is dropped. ``held`` are the calls
    held for a human, as ``(id, tool, arguments, declared call)``. The calls queued behind them never started: their
    row says so (``not_run``), unless ``still_queued``: they are still queued behind a kept hold and run, or are
    answered, later. A call already answered is skipped, so a pause followed by an abort answers nothing twice.
    Returns the ledger and the ids it answered (the caller forgets them).
    """
    answered = {r.correlation_id for r in ledger.rows if r.response_kind in {"ERROR", "TOOL_RESULT"}}
    held_by_id = {cid: (name, args, call_id) for cid, name, args, call_id in held}
    done: list[int] = []
    for cid in [*cancelled, *(c for c in held_by_id if c not in cancelled)]:
        if cid in answered:
            continue
        name, args = calls.get(cid, ("", {}))
        call_id = slots.get(cid, "")
        if cid in held_by_id:
            name, args, call_id = held_by_id[cid]
        ledger, _ = _placeholder(
            ledger, cid=cid, text=text, tool_name=name, tool_arguments=args, call_id=call_id, response_kind="ERROR"
        )
        done.append(cid)
    if still_queued:
        return ledger, tuple(done)
    declared = {r.call_id for r in ledger.rows if r.call_id and r.response_kind in {"ERROR", "TOOL_RESULT"}}
    for item in queued:
        if str(item.get("call_id") or "") in declared:
            continue
        ledger, _ = _placeholder(
            ledger,
            text=not_run,
            tool_name=str(item.get("tool_name") or ""),
            tool_arguments=dict(item.get("tool_arguments") or {}),
            call_id=str(item.get("call_id") or ""),
            response_kind="ERROR",
        )
    return ledger, tuple(done)


def _restore(ledger: Ledger, rows: tuple[RunEvent, ...], allocated_high: int, next_seq: int) -> tuple[Ledger, None]:
    """The ledger as a checkpoint held it, ids and sequence numbers included.

    A checkpoint older than the allocator carries neither counter: they are rebuilt from the rows, and a row without
    a ``seq`` is numbered in order.
    """
    rows = tuple(r if r.seq > 0 else r.stamped(position) for position, r in enumerate(rows, start=1))
    return (
        Ledger(
            rows,
            max(next_seq, max((r.seq for r in rows), default=0)),
            max(allocated_high, max((r.correlation_id for r in rows), default=0)),
        ),
        None,
    )


_W = frozenset
LEDGER = Store(
    "ledger",
    Ledger,
    {
        "alloc": Op(_alloc, _W({"allocated_high"}), "an id is handed out"),
        "append": Op(_append, _W({"rows", "next_seq", "allocated_high"}), "a fact is accepted"),
        "append_inflight": Op(_append_inflight, _W({"rows", "next_seq", "allocated_high"}), "a batch answer, by id"),
        "placeholder": Op(_placeholder, _W({"rows", "next_seq", "allocated_high"}), "a call did not run"),
        "interrupted": Op(_interrupted, _W({"rows", "next_seq", "allocated_high"}), "calls a pause or abort cut off"),
        "restore": Op(_restore, _W(Ledger._fields), "a checkpoint is read"),
    },
)
step = LEDGER.step


def answered(ledger: Ledger, kinds: frozenset[str] | set[str]) -> set[int]:
    """The ids that have a row of one of these kinds."""
    return {r.correlation_id for r in ledger.rows if r.response_kind in kinds}


def latest(ledger: Ledger) -> RunEvent | None:
    """Newest row by ``seq``, not by position (a batch answer goes in by id)."""
    if not ledger.rows:
        return None
    return max(ledger.rows, key=_seq)


def _seq(row: RunEvent) -> int:
    return row.seq
