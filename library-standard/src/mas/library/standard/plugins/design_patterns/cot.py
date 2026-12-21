#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Chain-of-Thought pattern plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.machines.design_pattern.decision import CallModel, Decision, Turn


class CotPlugin(ReactPlugin):
    plugin_id = "cot@v1"
    TRACE_MODEL = "cot"
    EVALUATED = "cot_evaluated"

    def _evaluate(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        last = turn.run.latest()
        if last is not None and last.next_step == "STOP" and turn.cot_pass < turn.config.max_cot_pass:
            return turn.data, CallModel(cot_pass=turn.cot_pass + 1)  # another pass over the same question
        return super()._evaluate(turn)
