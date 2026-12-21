#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plan-and-Execute design pattern."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.kernel.response_text import response_text_from_run
from mas.runtime.kernel.state import QProduct
from mas.runtime.machines.design_pattern.decision import Answer, CallModel, CallTool, Decision, Quietly, Turn, Wait
from mas.runtime.schema.egress import EmitClientResponse

_PHASE_PLAN = "PLAN"
_PHASE_ACT = "ACT"
_PHASE_SYNTH = "SYNTH"
_PHASE_REPLAN = "REPLAN"


def _parse_plan(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", stripped)
    if fence:
        stripped = fence.group(1).strip()
    for candidate in (stripped,):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "plan" in parsed:
                return list(parsed["plan"])
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
    for pattern in (r"\{[\s\S]*\}", r"\[[\s\S]*\]"):
        m = re.search(pattern, stripped)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict) and "plan" in parsed:
                    return list(parsed["plan"])
                if isinstance(parsed, list):
                    return parsed
            except json.JSONDecodeError:
                continue
    return []


class PlanExecutePlugin(ReactPlugin):
    plugin_id = "plan_execute@v1"
    TRACE_MODEL = None  # it plans, then calls the tools of the plan: not the react schedule

    def protocol_lines(self, q: QProduct | None) -> list[str]:
        phase = (q.dp_data.get("phase") if q else None) or _PHASE_PLAN
        if phase == _PHASE_SYNTH:
            return [
                "=== PLAN-AND-EXECUTE: FINAL SYNTHESIS ===",
                "All planned steps executed. Write a complete user-facing answer from tool results above.",
            ]
        if phase in (_PHASE_PLAN, _PHASE_REPLAN):
            return [
                "=== PLAN-AND-EXECUTE PROTOCOL ===",
                'Output ONLY JSON: {"plan": [{"tool": "name", "arguments": {...}}, ...]}',
                "No markdown fences. Every step must use an available tool name.",
            ]
        return []

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return self._fresh(turn.data)

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        """A steer from idle starts a turn, which plans again."""
        return self._fresh(turn.data) if turn.idle else turn.data

    @staticmethod
    def _fresh(data: Mapping[str, Any]) -> dict[str, Any]:
        """The data of a turn that starts in the plan phase. Only this pattern's keys: a parent state machine keeps
        its own."""
        return {**data, "phase": _PHASE_PLAN, "plan": [], "executed_idx": 0, "failures": 0}

    def _evaluate(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        last = turn.run.latest()
        if last is None:
            return turn.data, Wait()
        data = turn.data
        phase = str(data.get("phase") or _PHASE_PLAN)

        if phase == _PHASE_PLAN and last.response_kind in ("MODEL_TEXT", "ERROR"):
            plan = _parse_plan(last.text)
            if not plan:
                prose = last.text.strip() or "No plan generated."
                return data, Quietly(Answer(EmitClientResponse(content=prose, finish_reason="stop")))
            return self._step({**data, "plan": plan, "phase": _PHASE_ACT, "executed_idx": 0}, 0)

        if phase == _PHASE_REPLAN and last.response_kind in ("MODEL_TEXT", "ERROR"):
            plan = _parse_plan(last.text)
            if plan:
                return self._step({**data, "plan": plan, "phase": _PHASE_ACT, "executed_idx": 0}, 0)
            return {**data, "phase": _PHASE_SYNTH}, Quietly(CallModel())

        if phase == _PHASE_ACT and last.response_kind == "TOOL_RESULT":
            idx = int(data.get("executed_idx") or 0) + 1
            data = {**data, "executed_idx": idx}
            if idx < len(data.get("plan") or []):
                return self._step(data, idx)
            return {**data, "phase": _PHASE_SYNTH}, Quietly(CallModel())

        if phase == _PHASE_SYNTH and last.response_kind in ("MODEL_TEXT", "ERROR"):
            content = last.text.strip() or response_text_from_run(turn.run, fallback="Done.")
            finish = "error" if last.response_kind == "ERROR" else "stop"
            return data, Quietly(Answer(EmitClientResponse(content=content, finish_reason=finish)))  # type: ignore[arg-type]

        return super()._evaluate(turn)

    @staticmethod
    def _step(data: dict[str, Any], index: int) -> tuple[Mapping[str, Any], Decision]:
        """Call the tool of step ``index`` of the plan; when the plan is done, ask the model for the synthesis."""
        plan = data.get("plan") or []
        if index >= len(plan):
            return {**data, "phase": _PHASE_SYNTH}, Quietly(CallModel())
        step = plan[index]
        return data, Quietly(CallTool(str(step.get("tool") or "tool"), dict(step.get("arguments") or {})))
