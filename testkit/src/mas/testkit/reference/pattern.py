#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Design patterns that declare what no shipped pattern does: arming timers, and a round bound of its own."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.machines.design_pattern.decision import Answer, CallTool, Decision, Turn
from mas.runtime.schema.egress import EmitClientResponse


class TimerPattern(ReactPlugin):
    """React whose tool call is a timer (it arms ``deadline`` for 30 s), that remembers the timers it armed and
    answers its own timer message without asking the model."""

    ARMS_TIMERS = True
    timer = ("timer_set", {"id": "deadline", "after_s": 30})

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        own = getattr(event, "sender", None) == "a" and getattr(event, "text", None) in turn.data.get("armed", [])
        return {**turn.data, "own_timer": own}

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        if turn.cause == "context" and turn.data.get("own_timer"):
            return {**turn.data, "own_timer": False}, Answer(EmitClientResponse(content="gave up waiting"))
        data, decision = super().decide(turn)
        last = turn.run.latest()
        if turn.cause == "return" and last is not None and last.next_step == "TOOL_CALL" and last.tool_name == "t":
            name, args = self.timer
            data = {**data, "armed": sorted({*data.get("armed", []), args["id"]})}
            return data, CallTool(name=name, arguments=dict(args))
        return data, decision


class BoundedPattern(ReactPlugin):
    """React that answers instead of asking for a third round."""

    LIMIT = 3
    ROUND_BOUND = 3

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return {**turn.data, "rounds": 0}

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return {**turn.data, "rounds": 0}  # a steer starts the rounds again, as a user input does

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        data, decision = super().decide(turn)
        last = turn.run.latest()
        if turn.cause == "return" and last is not None and last.response_kind == "MODEL_TEXT":
            rounds = turn.data.get("rounds", 0) + 1
            data = {**data, "rounds": rounds}
            if rounds >= self.LIMIT and last.next_step == "TOOL_CALL":
                return data, Answer(EmitClientResponse(content="round limit"))
        return data, decision
