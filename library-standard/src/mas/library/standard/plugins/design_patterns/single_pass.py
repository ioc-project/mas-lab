#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Single-pass design-pattern plugin (not a workflow topology)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.plugins.design_patterns.base import refuse_unknown_params
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.response_text import response_text_from_run
from mas.runtime.machines.design_pattern.decision import Answer, CallModel, Decision, Turn, Wait
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EmitClientResponse


class SinglePassPlugin(DesignPatternPlugin):
    plugin_id = "single_pass@v1"
    TRACE_MODEL = "single_pass"
    EVALUATED = "settled"
    SENDS_TOOL_CALLS = False  # one model call, then the answer
    USES = frozenset({"model.call", "steer.interrupt", "steer.redirect"})
    PARAMS: ClassVar[frozenset[str]] = frozenset()  # the params it reads: none

    def validate_params(self, config: KernelConfig) -> None:
        refuse_unknown_params(self.plugin_id, config, self.PARAMS, strict_by_default=False)

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        if turn.cause == "context":
            return turn.data, CallModel()  # one model call
        if not turn.run.events:
            return turn.data, Wait()
        latest = turn.run.latest()
        content = response_text_from_run(turn.run, fallback=(latest.text if latest is not None else "") or "Done.")
        return turn.data, Answer(EmitClientResponse(content=content))
