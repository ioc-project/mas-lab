#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.budget`` through the real bootstrap: one ceiling for the turns and for the engine's own LLM calls.

The bootstrap parses the spec to build the engine and again to build the instance. The engine's own
calls (the history summarizer) must count on what the kernel counts on, so both draw on one ceiling.
Passes unchanged on the code that held the counts in the engine.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
from mas.runtime.doors import engine_summary_call

REFUSAL = "Budget exceeded: max LLM calls reached."


class _Llm:
    kind = "openai"

    def __init__(self) -> None:
        self.calls = 0

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        self.calls += 1
        return {"role": "assistant", "content": "ok", "finish_reason": "stop"}


def _instantiate(spec: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **options: Any):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "ci-test-unused")
    manifest = {"metadata": {"name": "agent"}, "spec": {"models": [{"id": "main", "model": "gpt-4o"}], **spec}}
    instance, _store = instantiate_runtime(
        InstantiationOptions(
            agent_manifest=manifest,
            manifest_dir=tmp_path,
            resolved_infra=resolve_infra_refs(["standard:openai"], anchor=tmp_path),
            enable_observability=False,
            **options,
        )
    )
    llm = _Llm()
    instance.driver.engine.llm_provider = llm
    return instance, llm


def _answers(instance: Any, text: str) -> list[str]:
    return [str(getattr(item, "content", item)) for item in instance.run_user_text(text).client_responses]


def test_the_engines_own_calls_draw_on_the_ceiling_the_turns_used(tmp_path: Path, monkeypatch) -> None:
    instance, llm = _instantiate({"budget": {"max_llm_calls": 2}}, tmp_path, monkeypatch)
    assert [_answers(instance, f"t{i}") for i in range(3)] == [["ok"], ["ok"], [REFUSAL]]
    engine = instance.driver.engine
    with pytest.raises(RuntimeError, match="history summarizer: LLM call budget exceeded"):
        asyncio.run(engine_summary_call(engine)([{"role": "user", "content": "x"}]))
    assert llm.calls == 2


def test_the_ceiling_leaves_room_for_the_summarizer_it_has_not_used(tmp_path: Path, monkeypatch) -> None:
    instance, llm = _instantiate({"budget": {"max_llm_calls": 2}}, tmp_path, monkeypatch)
    assert _answers(instance, "first") == ["ok"]
    engine = instance.driver.engine
    assert asyncio.run(engine_summary_call(engine)([{"role": "user", "content": "x"}])) == "ok"
    assert _answers(instance, "second") == [REFUSAL]
    assert llm.calls == 2


def test_the_ceiling_holds_with_governance_off(tmp_path: Path, monkeypatch) -> None:
    instance, llm = _instantiate({"budget": {"max_llm_calls": 1}}, tmp_path, monkeypatch, enable_governance=False)
    assert [_answers(instance, f"t{i}") for i in range(3)] == [["ok"], [REFUSAL], [REFUSAL]]
    assert llm.calls == 1
