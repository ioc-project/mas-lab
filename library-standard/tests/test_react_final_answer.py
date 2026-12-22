# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A react agent whose last model reply is empty has no answer: it never returns the last tool output."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.kernel import pattern
from mas.runtime.kernel.client_response import NO_TEXT_ANSWER
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState, RunEvent


def _end(*rows: tuple[str, str]):
    plugin = ReactPlugin()
    kernel = RuntimeKernel(plugin=plugin)
    for i, (kind, text) in enumerate(rows, start=1):
        kernel.run.append(RunEvent(correlation_id=i, response_kind=kind, next_step="NONE", text=text))
    kernel.q.dp = DpState.EVALUATING
    return pattern.evaluate(plugin, kernel.q, kernel.run, kernel.config)[0]


def test_the_answer_is_the_last_model_reply() -> None:
    reply = _end(("TOOL_RESULT", "Role-confidential file"), ("MODEL_TEXT", "Done."))
    assert (reply.content, reply.finish_reason) == ("Done.", "stop")


def test_an_empty_last_reply_after_a_tool_result_ends_with_an_error_not_the_tool_output() -> None:
    reply = _end(("TOOL_RESULT", "Role-confidential file"), ("MODEL_TEXT", ""))
    assert (reply.content, reply.finish_reason) == (NO_TEXT_ANSWER, "error")
