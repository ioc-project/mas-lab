#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The summarizer's own limits (``max_input_tokens``, ``on_overflow``) are accepted by the agent schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.ctl.validate.validator import validate_file
from mas.library.standard.plugins.context.conversation import SummarizingConversation
from mas.runtime.contracts.cm_factory import CMFactory

_AGENT = """\
apiVersion: mas/v1
kind: Agent
metadata: {{name: a}}
spec:
  models: [{{id: main, model: gpt-4o-mini}}]
  context_manager:
    type: summarising
    params:
      summarizer: {{type: llm, params: {params}}}
  design_pattern: {{type: react}}
  description: x
"""


def _errors(tmp_path: Path, params: str) -> list[str]:
    path = tmp_path / "agent.yaml"
    path.write_text(_AGENT.format(params=params), encoding="utf-8")
    return [i.message for i in validate_file(path, kind="agent").issues if i.level == "error"]


def test_the_summarizer_limits_validate(tmp_path: Path) -> None:
    assert _errors(tmp_path, "{max_input_tokens: 8000, on_overflow: error}") == []


@pytest.mark.parametrize("params", ["{max_input_tokens: 0}", "{on_overflow: ignore}", "{max_input_tokens: lots}"])
def test_a_bad_summarizer_limit_is_refused(tmp_path: Path, params: str) -> None:
    assert _errors(tmp_path, params)


def test_the_limits_reach_the_summarizer() -> None:
    spec = {
        "type": "summarising",
        "params": {"summarizer": {"type": "llm", "params": {"max_input_tokens": 8000, "on_overflow": "error"}}},
    }
    cm = CMFactory.create(spec=spec)
    assert isinstance(cm, SummarizingConversation)
    assert (cm._summarizer.max_input_tokens, cm._summarizer.on_overflow) == (8000, "error")
