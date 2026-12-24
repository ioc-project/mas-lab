#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""The examples and the lab of this package stay valid: they parse, compile, bind and score."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from mas.library.memory_goodmem import goodmem
from mas.runtime.contracts.memory_contract import MemoryBinding
from mas.runtime.secrets.ref import SecretRef

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[1]
EXAMPLES = PACKAGE / "examples"
LAB = PACKAGE / "labs" / "goodmem.lab"
BIN = Path(sys.executable).parent
UUID = "02922ba9-2708-48f4-8762-559f88442f1c"

FLAVOURS = sorted([*EXAMPLES.glob("*/flavour*.yaml"), LAB / "flavours" / "goodmem.yaml"])
MANIFESTS = sorted([*EXAMPLES.glob("0[1-4]-*/agent.yaml"), EXAMPLES / "05-shared-space" / "mas.yaml"])


def _rows(flavour: Path):
    bind = yaml.safe_load(flavour.read_text(encoding="utf-8"))["spec"]["bind"]
    for name, row in (bind.get("memory") or {}).items():
        yield name, row
    for agent in (bind.get("agents") or {}).values():
        for name, row in (agent.get("memory") or {}).items():
            yield name, row


@pytest.mark.parametrize("flavour", FLAVOURS, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_every_flavour_row_is_a_valid_goodmem_binding(flavour):
    rows = list(_rows(flavour))
    assert rows
    for name, row in rows:
        row = dict(row)
        assert row["space_id"].startswith("REPLACE-WITH-"), "the example must say a space id is to be set"
        row["space_id"] = UUID
        assert row.pop("plugin") == "goodmem"
        url, secret = row.pop("url"), SecretRef(name=row.pop("secret")["secret"])
        binding = MemoryBinding(name=name, agent_id="a", url=url, secret=secret, params=row)
        assert str(goodmem.GoodMemMemoryProvider.from_binding(binding).space_id) == UUID


@pytest.mark.parametrize("manifest", MANIFESTS, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_every_example_compiles_with_the_default_store(manifest):
    """Without a Flavour a memory is a SQLite file, so the examples compile on a machine with no GoodMem."""
    cli = BIN / "mas-ctl"
    if not cli.is_file():
        pytest.skip("mas-ctl is not in the venv")
    seed = manifest.parent / "seed.yaml"
    args = ["-o", str(seed)] if seed.is_file() else []
    done = subprocess.run([str(cli), "compile", str(manifest), *args], capture_output=True, text=True, timeout=85)
    assert done.returncode == 0, done.stderr
    assert "sqlite:" in done.stdout


def test_the_lab_dry_runs():
    cli = BIN / "mas-lab"
    if not cli.is_file():
        pytest.skip("mas-lab is not in the venv")
    done = subprocess.run(
        [str(cli), "benchmark", "run", str(LAB / "experiment.yaml"), "--dry-run"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=85,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert "Total      : 24 executions" in done.stdout


def test_a_scenario_flavour_is_a_name_that_resolves_to_a_file_of_the_lab():
    """The benchmark reads `flavour:` as a name and looks for flavours/<name>.yaml; a path would fall back to SQLite."""
    scenarios = yaml.safe_load((LAB / "experiment.yaml").read_text())["experiment"]["scenarios"]
    named = {sc["id"]: sc["flavour"] for sc in scenarios if sc.get("flavour")}
    assert set(named) == {"goodmem-tools", "goodmem-context"}
    for name in named.values():
        assert (LAB / "flavours" / f"{name}.yaml").is_file(), name


def test_the_dataset_expects_only_seeded_facts():
    seeded = {
        s["key"] for s in yaml.safe_load((LAB / "overlays/facts-seed.yaml").read_text())["spec"]["patch"]["memory_seed"]
    }
    items = yaml.safe_load((LAB / "datasets/pantry-questions.yaml").read_text())["spec"]["items"]
    assert len(seeded) == 12
    assert {k for item in items for k in item["expected_facts"]} <= seeded
    text = {
        s["key"]: s["content"].lower()
        for s in yaml.safe_load((LAB / "overlays/facts-seed.yaml").read_text())["spec"]["patch"]["memory_seed"]
    }
    for item in items:
        facts = " ".join(text[k] for k in item["expected_facts"])
        assert item["answer_contains"]
        assert all(w.lower() in facts or not item["expected_facts"] for w in item["answer_contains"]), item["id"]


# --- the scorer ---------------------------------------------------------------------------------------------------


@pytest.fixture
def scorer(monkeypatch):
    monkeypatch.syspath_prepend(str(LAB))
    from goodmem_lab.steps import eval_recall

    return eval_recall


def _search(output):
    return {"kind": "tool_call_end", "tool_name": "search_facts", **output}


def _answer(text):
    return {"kind": "llm_call_end", "finish_reason": "stop", "output": text}


def test_scoring_a_tool_run_reads_keys_from_every_trace_shape(scorer):
    item = {"expected_facts": ["p05", "p06"], "answer_contains": ["Lindqvist", "Sunday"]}
    items = [{"key": "p05"}, {"key": "p06"}, {"key": "p09"}]
    for shape in (
        {"output": json.dumps({"items": items})},
        {"result": {"status": "ok", "result": {"items": items}}},
    ):
        events = [_search(shape), _answer("Marta Lindqvist coaches you; your long run is on Sunday.")]
        row = scorer.score(item, events, "search_facts")
        assert row["answer_correct"] == 1 and row["searched"] == 1 and row["recall"] == 1.0
        assert row["retrieved_ids"] == "p05,p06,p09"


def test_a_partial_answer_and_a_partial_retrieval_score_partly(scorer):
    item = {"expected_facts": ["p05", "p06"], "answer_contains": ["Lindqvist", "Sunday"]}
    events = [_search({"output": json.dumps({"items": [{"key": "p05"}]})}), _answer("Marta Lindqvist.")]
    row = scorer.score(item, events, "search_facts")
    assert (row["answer_correct"], row["recall"]) == (0, 0.5)


def test_a_prompt_run_has_an_answer_and_no_recall(scorer):
    item = {"expected_facts": ["p03"], "answer_contains": ["417"]}
    row = scorer.score(item, [_answer("Your bib number is 417.")], "search_facts")
    assert (row["answer_correct"], row["searched"], row["recall"]) == (1, 0, None)


def test_a_control_question_needs_no_search_and_a_cut_off_call_is_no_answer(scorer):
    item = {"expected_facts": [], "answer_contains": ["42"]}
    assert scorer.score(item, [_answer("42")], "search_facts")["answer_correct"] == 1
    cut = {"kind": "llm_call_end", "finish_reason": "length", "output": "42"}
    assert scorer.score(item, [cut], "search_facts")["answer_correct"] == 0
    assert scorer.score(item, [], "search_facts")["answer_correct"] == 0
