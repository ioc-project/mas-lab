#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tree-of-Thoughts design pattern."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from mas.library.standard.plugins.design_patterns.cot import CotPlugin
from mas.runtime.kernel.state import QProduct
from mas.runtime.machines.design_pattern.decision import CallModel, Decision, Quietly, Turn, Wait


def _parse_thoughts(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    try:
        parsed = json.loads(text.strip())
        if isinstance(parsed, dict) and "thoughts" in parsed:
            return list(parsed["thoughts"])
        if isinstance(parsed, list):
            return parsed
    except json.JSONDecodeError:
        pass
    return [{"content": text[:200], "score": 0.5}]


class TreeOfThoughtsPlugin(CotPlugin):
    plugin_id = "tree_of_thoughts@v1"
    TRACE_MODEL = None  # it adds passes of its own to the cot schedule

    def protocol_lines(self, q: QProduct | None) -> list[str]:
        phase = (q.dp_data.get("tot_phase") if q else None) or "GENERATE"
        if phase == "GENERATE":
            return [
                "=== TREE-OF-THOUGHTS PROTOCOL ===",
                'Respond with JSON: {"thoughts": [{"content": "...", "score": 0.0-1.0}, ...]}',
                "Explore multiple reasoning paths before concluding.",
            ]
        if phase == "FINALIZE":
            return [
                "=== TREE-OF-THOUGHTS: SYNTHESIS ===",
                "Select the best reasoning path and give the final user-facing answer.",
            ]
        return []

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        """A turn starts from the generate phase. Only this pattern's keys: a parent state machine keeps its own."""
        return {**turn.data, "tot_phase": "GENERATE", "tot_pass": 0, "best_score": 0.0}

    def _evaluate(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        last = turn.run.latest()
        if last is None:
            return turn.data, Wait()
        tot_pass = int(turn.data.get("tot_pass") or 0)
        max_passes = max(turn.config.max_cot_pass, 2)

        if last.next_step == "STOP" and tot_pass < max_passes - 1:
            thoughts = _parse_thoughts(last.text)
            best = max((t.get("score", 0.0) for t in thoughts), default=0.0)
            data = {
                **turn.data,
                "best_score": max(float(turn.data.get("best_score") or 0), best),
                "tot_pass": tot_pass + 1,
            }
            if tot_pass + 1 >= max_passes - 1:
                data["tot_phase"] = "FINALIZE"
            return data, Quietly(CallModel(cot_pass=tot_pass + 1))

        return super()._evaluate(turn)
