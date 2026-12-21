#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Introspection / reflection pattern — self-critique pass before final answer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from mas.library.standard.plugins.design_patterns.cot import CotPlugin
from mas.runtime.machines.design_pattern.decision import Decision, Turn


class IntrospectionPlugin(CotPlugin):
    """Reflection/introspection — extra LLM critique pass (tutorial ``reflection`` overlay)."""

    plugin_id = "introspection@v1"
    TRACE_MODEL = None  # it adds passes of its own to the cot schedule

    def _evaluate(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        if turn.config.max_cot_pass < 2:  # a critique pass needs a second pass
            turn = replace(turn, config=replace(turn.config, max_cot_pass=2))
        return super()._evaluate(turn)


ReflectionPlugin = IntrospectionPlugin
