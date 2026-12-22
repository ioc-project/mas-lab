#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Accepted facts on the run log.

The next model prompt is composed of three functions:

1. Append an accepted fact (the engine return, or a placeholder when a
   tool did not run). Pause, retry, and hard halt skip this step.
2. After the kernel step, take ``run.since(snapshot)`` — rows whose
   ``seq`` is new. Parallel returns re-sort the list by id, so a new
   row can land in the middle; ``seq`` does not move with the index.
3. Copy each of those rows into the chat transcript.

A new governance action needs an explicit arm and a test that checks
whether a log row was appended. Do not put vendor prompt JSON in the
kernel.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.runtime.kernel.state import QProduct, RunEvent, RunLedger
from mas.runtime.schema.ingress import EngineIoReturn, ToolCallSpec


def result_row(q: QProduct, event: EngineIoReturn, refused: bool) -> RunEvent:
    """The row a result makes, named for the call it answers: results can arrive and be released in any order, and the
    transcript binds a result to its tool call by this, not by position."""
    calls, answers_call = q.calls, event.response_kind in {"TOOL_RESULT", "ERROR"}
    called = calls.by_cid.get(event.correlation_id)
    if called is None and calls.tool_name and event.correlation_id == calls.pending_cid:
        called = (calls.tool_name, calls.tool_args)  # the single call just sent (a batch has its own map)
    return from_engine_return(
        event,
        called=called if answers_call else None,
        call_id=calls.slots.get(event.correlation_id, ""),
        placeholder=refused,
    )


def arrives_out_of_order(run: RunLedger, event: EngineIoReturn) -> bool:
    """A result that is not the newest id (siblings of a batch, a result released by a hold) goes in by id."""
    return bool(run.events) and event.correlation_id < run.events[-1].correlation_id


def batch_of(specs: Sequence[ToolCallSpec]) -> list[dict]:
    """The calls of a model reply that asked for several, as the kernel keeps them until it schedules them."""
    return [{"tool_name": spec.tool_name, "tool_arguments": dict(spec.tool_arguments)} for spec in specs]


def preempted(finish_reason: str | None) -> bool:
    """The model was cut off (preempted) or its prefix replaced: the turn does not go on from this reply."""
    return finish_reason in {"preempted", "replaced"}


def from_engine_return(
    event: EngineIoReturn,
    *,
    called: tuple[str, dict] | None = None,
    call_id: str = "",
    placeholder: bool = False,
) -> RunEvent:
    """The row an engine return makes. ``called``: the tool call a result answers (name, arguments), which the row
    names instead of what the return says; ``call_id``: the declared call it runs; ``placeholder``: the row stands
    for a result governance dropped."""
    parallel = tuple((str(spec.tool_name), dict(spec.tool_arguments or {})) for spec in (event.parallel_tools or ()))
    return RunEvent(
        correlation_id=event.correlation_id,
        response_kind=event.response_kind,
        next_step=event.next_step,
        text=event.text or "",
        tool_name=called[0] if called is not None else event.tool_name or "",
        tool_arguments=dict(called[1]) if called is not None else dict(event.tool_arguments or {}),
        parallel_tools=parallel,
        finish_reason=event.finish_reason or "",
        provider_state=dict(event.provider_state or {}),
        placeholder=placeholder,
        call_id=call_id,
        failure_class=event.failure_class or "",
    )


def max_event_seq(events: Sequence[Any] | None) -> int:
    """Highest ``seq`` already on the log (0 if empty)."""
    if not isinstance(events, (list, tuple)) or not events:
        return 0
    return max(int(getattr(row, "seq", 0) or 0) for row in events)


def new_run_events(events: Sequence[Any] | None, seen_seq: int) -> list[Any]:
    """Rows stamped after ``seen_seq``. Prefer ``RunLedger.since`` in production."""
    if not isinstance(events, (list, tuple)):
        return []
    return [row for row in events if int(getattr(row, "seq", 0) or 0) > seen_seq]
