#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from mas.lab.cli.commands.benchmark.reproducible import non_reproducible_reasons


def _lab(tmp_path: Path, body: str) -> Path:
    exp = tmp_path / "exp.yaml"
    exp.write_text(f"experiment:\n{body}  scenarios:\n    - id: a\n")
    return exp


def test_a_lab_that_names_its_model_is_reproducible_without_any_infra(tmp_path: Path) -> None:
    assert non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: gpt-4o\n")) == []


def test_the_model_shorthand_counts(tmp_path: Path) -> None:
    assert non_reproducible_reasons(_lab(tmp_path, "  model: gpt-4o-mini\n")) == []


def test_a_scenario_can_name_its_own_model(tmp_path: Path) -> None:
    exp = tmp_path / "exp.yaml"
    exp.write_text("experiment:\n  scenarios:\n    - id: a\n      models: {main: gpt-4o}\n")
    assert non_reproducible_reasons(exp) == []


def test_a_lab_that_names_no_model_leaves_the_choice_to_the_machine(tmp_path: Path) -> None:
    assert "names no model" in non_reproducible_reasons(_lab(tmp_path, ""))[0]


def test_any_is_not_a_model(tmp_path: Path) -> None:
    assert non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: any\n"))


def _with_machine_infra(monkeypatch, **fields) -> None:
    import mas.ctl.compose.runner as runner
    from mas.ctl.compose.models import ResolvedInfra

    monkeypatch.setattr(runner, "resolve_workspace_infra", lambda *a, **k: ResolvedInfra(**fields))


def test_a_generation_limit_set_by_the_machine_is_not_reproducible(tmp_path: Path, monkeypatch) -> None:
    _with_machine_infra(monkeypatch, llm_proxy={"generation": {"max_tokens": 50}})
    reasons = non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: gpt-4o\n"))
    assert "generation limits" in reasons[0] and "does not declare" in reasons[0]


def test_a_failure_injected_by_the_machine_is_not_reproducible(tmp_path: Path, monkeypatch) -> None:
    _with_machine_infra(monkeypatch, llm_proxy={"pipeline": [{"layer": "fault_inject"}]})
    reasons = non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: gpt-4o\n"))
    assert "`fault_inject` step" in reasons[0]


def test_a_cache_or_a_scheduler_changes_no_result(tmp_path: Path, monkeypatch) -> None:
    _with_machine_infra(monkeypatch, llm_proxy={"pipeline": [{"layer": "llm_cache"}, {"layer": "llm_scheduler"}]})
    assert non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: gpt-4o\n")) == []


def test_routing_alone_is_always_allowed(tmp_path: Path, monkeypatch) -> None:
    _with_machine_infra(monkeypatch, llm_proxy={"api_base": "http://x", "mappings": {"gpt-4o": "azure/gpt-4o"}})
    assert non_reproducible_reasons(_lab(tmp_path, "  models:\n    main: gpt-4o\n")) == []


def test_a_behaviour_the_lab_carries_itself_is_declared(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra" / "faults.yaml").write_text("kind: InfraMiddleware\n")
    exp = tmp_path / "exp.yaml"
    exp.write_text(
        "experiment:\n  models:\n    main: gpt-4o\n  scenarios:\n    - id: a\n      infra_refs: [infra/faults.yaml]\n"
    )
    import mas.ctl.infra.resolve as resolve
    from mas.ctl.compose.models import ResolvedInfra

    faults = {"pipeline": [{"layer": "fault_inject"}]}
    _with_machine_infra(monkeypatch, llm_proxy=faults)
    monkeypatch.setattr(resolve, "resolve_infra_refs", lambda *a, **k: ResolvedInfra(llm_proxy=faults))
    assert non_reproducible_reasons(exp) == []
