#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``rules`` router: the first rule a call matches names the model, by label or by name.

    models:
      router:
        type: rules
        params:
          rules:
            - {when: {modalities: [image]}, use: vision}   # a hint of a served row, or a model name
            - {when: {min_prompt_chars: 4000}, use: strong}
          default: cheap

A rule matches when every key of its ``when`` holds: ``modalities`` (the call carries all of them), ``tools`` (the
call offers tools, or not), ``min_prompt_chars`` / ``max_prompt_chars`` (the length of the last user message). A rule
with no ``when`` always matches. ``use`` and ``default`` name a ``hints`` label first, then a model. A call that no
rule matches and that has no ``default`` goes to the model it asked for.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Self

from mas.runtime.contracts.model_router import ModelRouter, RouteCandidate, RouteRequest, RoutingError


class RulesRouter(ModelRouter):
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "rules": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["use"],
                    "additionalProperties": False,
                    "properties": {
                        "use": {"type": "string", "minLength": 1},
                        "when": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "modalities": {"type": "array", "items": {"type": "string"}},
                                "tools": {"type": "boolean"},
                                "min_prompt_chars": {"type": "integer", "minimum": 0},
                                "max_prompt_chars": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "default": {"type": "string", "minLength": 1},
        },
        "examples": [{"rules": [{"when": {"modalities": ["image"]}, "use": "vision"}], "default": "cheap"}],
    }

    def __init__(self, rules: Sequence[Mapping[str, Any]], default: str | None) -> None:
        self._rules = [dict(rule) for rule in rules]
        self._default = default

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        return cls(params.get("rules") or [], params.get("default"))

    def route(self, request: RouteRequest, candidates: Sequence[RouteCandidate]) -> str:
        for rule in self._rules:
            if _matches(rule.get("when") or {}, request):
                return _named(rule["use"], candidates)
        if self._default:
            return _named(self._default, candidates)
        return request.model


def _matches(when: Mapping[str, Any], request: RouteRequest) -> bool:
    if "modalities" in when and not set(when["modalities"]) <= request.modalities:
        return False
    if "tools" in when and bool(when["tools"]) != request.tools:
        return False
    size = len(request.prompt)
    if "min_prompt_chars" in when and size < when["min_prompt_chars"]:
        return False
    return not ("max_prompt_chars" in when and size > when["max_prompt_chars"])


def _named(name: str, candidates: Sequence[RouteCandidate]) -> str:
    """The model of the candidate a hint, else a model name, picks. Several candidates on a hint: the first."""
    for candidate in candidates:
        if name.lower() in (hint.lower() for hint in candidate.hints):
            return candidate.model
    for candidate in candidates:
        if name == candidate.model:
            return candidate.model
    offered = ", ".join(sorted({h for c in candidates for h in c.hints} | {c.model for c in candidates}))
    raise RoutingError(f"rule names {name!r}, which is no served model or hint. On offer: {offered}")
