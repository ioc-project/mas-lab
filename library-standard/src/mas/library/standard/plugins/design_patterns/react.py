#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""ReAct design-pattern plugin (reference)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.plugins.design_patterns.base import refuse_unknown_params
from mas.runtime.kernel.client_response import final_answer_from_run
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.machines.design_pattern.decision import (
    Answer,
    CallMemory,
    CallModel,
    CallTool,
    CallTools,
    CallTransport,
    Decision,
    Turn,
    Wait,
)
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin


class ReactPlugin(DesignPatternPlugin):
    plugin_id = "react@v1"
    TRACE_MODEL = "react"
    EVALUATED = "evaluated"
    #: It asks the model and calls tools, and takes a steer at idle or in the middle of a turn.
    USES = frozenset({"model.call", "tools.call", "steer.interrupt", "steer.redirect"})
    PARAMS: ClassVar[frozenset[str]] = frozenset()  # the params it reads: none

    def validate_params(self, config: KernelConfig) -> None:
        refuse_unknown_params(self.plugin_id, config, self.PARAMS, strict_by_default=False)

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        if turn.cause == "context":
            return turn.data, CallModel()  # the first move of a turn: ask the model
        return self._evaluate(turn)

    def _evaluate(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        """What the model's last reply asks for: a tool, several, another model call, a delegation, or the answer."""
        last = turn.run.latest()
        if last is None:
            return turn.data, Wait()
        if last.next_step == "TOOL_CALL":
            return turn.data, CallTool()
        if last.next_step == "PARALLEL_TOOL_CALLS":
            return turn.data, CallTools()
        if last.next_step == "LLM_CALL":
            return turn.data, CallModel()
        if last.next_step == "DELEGATE":
            if turn.config.enable_memory_egress:
                return turn.data, CallMemory()
            if turn.config.enable_transport_egress:
                return turn.data, CallTransport()
        return turn.data, Answer(final_answer_from_run(turn.run))
