#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab dataset list`` and ``show`` read the items of a dataset manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from mas.lab.cli import app

_DATASET = """\
apiVersion: lab/v1
kind: Dataset
metadata: {name: qa, version: v1}
spec:
  source:
    kind: jsonl
    path: rows.jsonl
    map:
      id: row_id
      inputs.user: "{question}"
      expectations.ground_truth: answer
      category: topic
"""


@pytest.fixture()
def dataset(tmp_path: Path) -> Path:
    rows = [
        {"row_id": "q-1", "question": "What is the capital of France?", "answer": "Paris", "topic": "geo"},
        {"row_id": "q-2", "question": "Who wrote Hamlet?", "answer": "Shakespeare", "topic": "lit"},
    ]
    (tmp_path / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    path = tmp_path / "qa.yaml"
    path.write_text(_DATASET)
    return path


def test_list_prints_one_line_per_item(dataset: Path) -> None:
    result = CliRunner().invoke(app, ["dataset", "list", str(dataset)])
    assert result.exit_code == 0, result.output
    assert "q-1\tgeo\tWhat is the capital of France?" in result.output
    assert "q-2\tlit\tWho wrote Hamlet?" in result.output


def test_show_prints_only_the_prompt_the_manifest_maps(dataset: Path) -> None:
    result = CliRunner().invoke(app, ["dataset", "show", str(dataset), "q-2"])
    assert result.exit_code == 0, result.output
    assert result.output == "Who wrote Hamlet?\n"


def test_show_json_has_the_expectations(dataset: Path) -> None:
    result = CliRunner().invoke(app, ["dataset", "show", str(dataset), "q-1", "--json"])
    assert result.exit_code == 0, result.output
    item = json.loads(result.output)
    assert item["id"] == "q-1"
    assert "Paris" in json.dumps(item)


def test_show_an_unknown_item_fails_naming_it(dataset: Path) -> None:
    result = CliRunner().invoke(app, ["dataset", "show", str(dataset), "nope"])
    assert result.exit_code != 0
    assert "no item 'nope'" in result.output
