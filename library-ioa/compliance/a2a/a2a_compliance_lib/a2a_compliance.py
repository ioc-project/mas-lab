from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.machines.design_pattern.decision import Answer, Decision, Turn
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.schema.ingress import UserInputReceived


class ScriptedResponsePlugin(DesignPatternPlugin):
    """Emit manifest-defined responses without invoking an LLM."""

    plugin_id = "scripted_response@v1"
    SENDS_TOOL_CALLS = False

    @staticmethod
    def _params(config: Any) -> dict[str, Any]:
        spec = config.agent_spec or {}
        binding = spec.get("design_pattern") or {}
        if not isinstance(binding, dict):
            return {}
        params = binding.get("params") or binding.get("config") or {}
        return params if isinstance(params, dict) else {}

    @staticmethod
    def _matches(rule: dict[str, Any], event: UserInputReceived) -> bool:
        turn_prefix = str(rule.get("turn_id_prefix") or "")
        prompt = rule.get("prompt")
        return (not turn_prefix or event.user_turn_id.startswith(turn_prefix)) and (
            prompt is None or event.text == str(prompt)
        )

    @classmethod
    def _response(cls, config: Any, event: UserInputReceived) -> dict[str, Any]:
        params = cls._params(config)
        for rule in params.get("rules") or []:
            if isinstance(rule, dict) and cls._matches(rule, event):
                response = rule.get("response") or {}
                return response if isinstance(response, dict) else {}
        default = params.get("default") or {}
        return default if isinstance(default, dict) else {}

    def start(self, turn: Turn, event: UserInputReceived) -> Mapping[str, Any]:
        """The response the manifest scripts for this input is the data of the turn."""
        return {"response": self._response(turn.config, event)}

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        response = turn.data.get("response") or {}
        return turn.data, Answer(
            EmitClientResponse(
                content=str(response.get("text") or ""),
                finish_reason=str(response.get("finish_reason") or "stop"),
                artifacts=tuple(response.get("artifacts") or ()),
                task_state=response.get("task_state"),
                stream_chunks=tuple(response.get("stream_chunks") or ()),
            )
        )
