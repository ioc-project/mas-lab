#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

from mas.lab.cli.commands.benchmark.reproducible import non_reproducible_reasons


def _lab(tmp_path: Path, refs: str) -> Path:
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra" / "llm.yaml").write_text("kind: LLMProxy\n")
    exp = tmp_path / "exp.yaml"
    exp.write_text(f"experiment:\n  scenarios:\n    - id: a\n{refs}")
    return exp


def test_a_lab_with_its_own_infra_is_reproducible(tmp_path: Path) -> None:
    assert non_reproducible_reasons(_lab(tmp_path, "      infra_refs: [infra/llm.yaml]\n")) == []


def test_a_scenario_without_infra_refs_reads_the_machine(tmp_path: Path) -> None:
    assert "names no infra_refs" in non_reproducible_reasons(_lab(tmp_path, ""))[0]


def test_an_infra_file_outside_the_lab_is_not_reproducible(tmp_path: Path) -> None:
    reasons = non_reproducible_reasons(_lab(tmp_path, "      infra_refs: [../elsewhere.yaml]\n"))
    assert "outside the lab folder" in reasons[0]


def test_a_named_infra_bundle_is_not_reproducible(tmp_path: Path) -> None:
    exp = _lab(tmp_path, "      infra_refs: [infra/llm.yaml]\n")
    assert "--infra" in non_reproducible_reasons(exp, infra_name="prod")[0]
