#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

import yaml
from mas.library.standard.plugins.context.summarizer import SUMMARIZE_INSTRUCTIONS, LlmSummarizer
from mas.runtime.aio import settle
from mas.runtime.contracts.cm_factory import CMFactory

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "context" / "summarizer-override"


def _agent() -> dict:
    return yaml.safe_load((SAMPLE / "agent.yaml").read_text(encoding="utf-8"))


def _expected_instructions() -> str:
    params = _agent()["spec"]["context_manager"]["params"]["summarizer"]["params"]
    return str(params["instructions"]).strip()


def test_sample_files_exist() -> None:
    assert (SAMPLE / "agent.yaml").is_file()
    assert (SAMPLE / "summarize_call.json").is_file()
    assert (SAMPLE / "README.md").is_file()
    readme = (SAMPLE / "README.md").read_text(encoding="utf-8")
    assert "library-standard/examples/context/summarizer-override" in readme
    assert "library-samples/apps" not in readme
    assert "params.instructions" in readme
    assert "token budget" in readme.lower() or "history token" in readme


def test_sample_agent_pins_model_and_instructions() -> None:
    spec = _agent()["spec"]
    summ = spec["context_manager"]["params"]["summarizer"]
    assert summ["type"] == "llm"
    assert summ["params"]["model"] == "summarizer"
    assert "Preserve city names" in summ["params"]["instructions"]
    ids = {m["id"]: m["model"] for m in spec["models"]}
    assert ids["summarizer"] == "gpt-4o-mini"


def test_sample_agent_validates() -> None:
    from mas.ctl.validate import validate_file

    result = validate_file(SAMPLE / "agent.yaml", kind="agent", strict=True, resolve_refs=True)
    assert result.ok, result.issues


def test_sample_payload_uses_example_instructions() -> None:
    payload = json.loads((SAMPLE / "summarize_call.json").read_text(encoding="utf-8"))
    assert payload["model"] == "gpt-4o-mini"
    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][0]["content"].strip() == _expected_instructions()
    assert payload["messages"][0]["content"].strip() != SUMMARIZE_INSTRUCTIONS


class _Engine:
    model = "gpt-4o"

    def __init__(self) -> None:
        self.seen: list[tuple[list, str | None]] = []

    def summarize_messages(self, messages, *, model=None):
        self.seen.append((messages, model))
        return "ok"


async def test_factory_loads_example_model_and_instructions() -> None:
    engine = _Engine()
    cm = CMFactory.create(manifest=_agent(), engine=engine)
    plugin = cm._summarizer
    assert isinstance(plugin, LlmSummarizer)
    assert plugin.model == "gpt-4o-mini"
    assert plugin.instructions == _expected_instructions()
    text = await settle(plugin.summarize([{"role": "user", "content": "hi"}]))
    assert text == "ok"
    assert engine.seen[0][0][0]["content"] == _expected_instructions()
    assert engine.seen[0][1] == "gpt-4o-mini"


def test_blank_instructions_keep_package_default() -> None:
    plugin = LlmSummarizer(instructions="  ")
    assert plugin.instructions == SUMMARIZE_INSTRUCTIONS


def test_text_view_shows_tool_calls_by_name_and_arguments() -> None:
    from mas.library.standard.plugins.context.summarizer import _text_view

    history = [
        {"role": "user", "content": "find it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "search_docs", "arguments": '{"q": "x"}'}},
                {"id": "c2", "type": "function", "function": {"name": "big", "arguments": "y" * 5000}},
            ],
        },
    ]
    view = _text_view(history)
    assert 'search_docs({"q": "x"})' in view
    assert "big(" in view and len(view) < 1000
