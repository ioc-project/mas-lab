#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Design patterns that declare what no shipped pattern does: arming timers, and a round bound of its own."""

from __future__ import annotations

from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.kernel.state import DpState
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.schema.ingress import EngineIoReturn, UserInputReceived


class TimerPattern(ReactPlugin):
    """React whose tool call is a timer (it arms ``deadline`` for 30 s), that remembers the timers it armed and
    answers its own timer message without asking the model."""

    ARMS_TIMERS = True
    timer = ("timer_set", {"id": "deadline", "after_s": 30})

    def handle_event(self, q, run, event, *, config):
        if isinstance(event, UserInputReceived) and event.sender == "a" and event.text in q.dp_data.get("armed", []):
            q.dp = DpState.IDLE
            return [EmitClientResponse(content="gave up waiting")]
        out = super().handle_event(q, run, event, config=config)
        if q.pending_tool_name == "t":
            q.pending_tool_name, q.pending_tool_args = self.timer[0], dict(self.timer[1])
        if q.pending_tool_name == "timer_set":
            q.dp_data["armed"] = sorted({*q.dp_data.get("armed", []), q.pending_tool_args["id"]})
        return out


class BoundedPattern(ReactPlugin):
    """React that answers instead of asking for a third round."""

    LIMIT = 3
    ROUND_BOUND = 3

    def handle_event(self, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            q.dp_data["rounds"] = 0
        elif (
            isinstance(event, EngineIoReturn)
            and event.response_kind == "MODEL_TEXT"
            and any(w.correlation_id == event.correlation_id for w in q.outbound_waits)
        ):
            q.dp_data["rounds"] = q.dp_data.get("rounds", 0) + 1
            if q.dp_data["rounds"] >= self.LIMIT and event.next_step == "TOOL_CALL":
                event = event.model_copy(update={"next_step": "STOP", "text": "round limit"})
        return super().handle_event(q, run, event, config=config)

    def on_steer(self, ctx, event, *, config):
        ctx.dp_data["rounds"] = 0  # a steer starts the rounds again, as a user input does
        return super().on_steer(ctx, event, config=config)
