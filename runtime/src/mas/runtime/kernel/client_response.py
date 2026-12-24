#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Build client-facing responses from run ledger state."""

from __future__ import annotations

from mas.runtime.kernel.response_text import response_text_from_run
from mas.runtime.kernel.state import RunLedger, ended_with
from mas.runtime.schema.egress import EmitClientResponse


def _error_finish(engine_finish: str) -> str:
    """A turn cut on purpose (a kill switch, a timer) says ``cancelled``; any other engine ERROR is an ``error``."""
    return "cancelled" if engine_finish == "cancelled" else "error"


def client_response_from_run(
    run: RunLedger,
    *,
    fallback: str = "I could not produce a response.",
) -> EmitClientResponse:
    """Emit ``finish_reason=error`` when the last run event is an engine ERROR."""
    content = response_text_from_run(run, fallback=fallback)
    finish: str = "stop"
    latest = run.latest()
    if latest is not None and latest.response_kind == "ERROR":
        finish = _error_finish(latest.finish_reason)
    return EmitClientResponse(content=content, finish_reason=finish, failure_class=ended_with(latest))  # type: ignore[arg-type]


NO_TEXT_ANSWER = (
    "The agent ended without a text answer: its last model reply was empty (for example cut at the token limit). "
    "A tool result is never returned as the answer."
)


def final_answer_from_run(run: RunLedger) -> EmitClientResponse:
    """The final answer is the last model reply, or the engine error that ended the run.

    A turn whose last row is an empty model reply, or a tool result, has no answer: it ends with
    ``finish_reason=error`` and says so, instead of returning the last tool output as the answer.
    """
    latest = run.latest()
    if latest is not None and latest.response_kind in ("MODEL_TEXT", "ERROR") and latest.text.strip():
        finish = _error_finish(latest.finish_reason) if latest.response_kind == "ERROR" else "stop"
        return EmitClientResponse(content=latest.text.strip(), finish_reason=finish, failure_class=ended_with(latest))  # type: ignore[arg-type]
    return EmitClientResponse(content=NO_TEXT_ANSWER, finish_reason="error")
