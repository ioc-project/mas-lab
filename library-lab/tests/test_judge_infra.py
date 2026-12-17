#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A model step names its own infra; the judge install and the prompt proposer pass it on."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import mas.library.eval.mce.runner as runner
import mas.library.eval.metrics.llm_json as llm_json
from mas.library.lab.steps.control import propose_prompts
from mas.library.lab.steps.eval import mce
from mas.library.lab.steps.eval.judge_infra import judge_infra


def _ctx(config_path: Path | None) -> Any:
    return SimpleNamespace(pipeline=SimpleNamespace(config_path=config_path), template_vars={})


def test_no_infra_refs_means_the_workspace_infra() -> None:
    assert judge_infra({}, _ctx(None)) == {}
    assert judge_infra({"infra_refs": ["", "  "]}, _ctx(None)) == {}


def test_infra_refs_are_relative_to_the_pipeline_file(tmp_path: Path) -> None:
    got = judge_infra({"infra_refs": ["judge.yaml"]}, _ctx(tmp_path / "pipeline.yaml"))
    assert got == {"infra_refs": ["judge.yaml"], "anchor": tmp_path}
    assert judge_infra({"infra_refs": ["judge.yaml"]}, _ctx(None)) == {"infra_refs": ["judge.yaml"], "anchor": None}


def test_the_judge_is_installed_with_the_steps_infra(monkeypatch, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def fake_install(**kwargs: Any) -> str:
        seen.update(kwargs)
        return "judge-x"

    monkeypatch.setattr(runner, "install_openai_llm_service", fake_install)
    monkeypatch.setattr(mce, "_resolve_judge", lambda config, ctx: SimpleNamespace(model="m", source="step"))
    model, source = mce._install_judge({"infra_refs": ["judge.yaml"]}, _ctx(tmp_path / "p.yaml"))
    assert (model, source) == ("judge-x", "step")
    assert seen["infra_refs"] == ["judge.yaml"] and seen["anchor"] == tmp_path


def test_the_proposer_calls_its_model_through_the_steps_infra(monkeypatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(propose_prompts, "_COMPLETE", None)
    monkeypatch.setattr(runner, "install_openai_llm_service", lambda **kw: seen.update(kw))
    monkeypatch.setattr(llm_json, "complete_json", lambda messages: {"candidates": []})
    out = propose_prompts._complete_json(
        n=1,
        scored="",
        traces="",
        instruction="i",
        model=None,
        ctx=_ctx(None),
        infra={"infra_refs": ["judge.yaml"], "anchor": None},
    )
    assert out == {"candidates": []}
    assert seen["infra_refs"] == ["judge.yaml"]
