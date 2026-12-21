#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The keys the pipeline loader knows are the keys of pipeline.schema.yaml (they were two hand-copied lists)."""

from __future__ import annotations

import warnings

import yaml
from mas.lab.benchmark.pipeline import _CONFIG_KNOWN_KEYS, _STEP_KNOWN_KEYS, PipelineConfig, PipelineStep
from mas.lab.schemas.paths import lab_schema_dir


def _schema() -> dict:
    return yaml.safe_load((lab_schema_dir() / "pipeline.schema.yaml").read_text(encoding="utf-8"))


def test_the_loader_knows_the_keys_of_the_schema():
    pipeline = _schema()["properties"]["pipeline"]
    assert _CONFIG_KNOWN_KEYS == frozenset(pipeline["properties"])
    assert _STEP_KNOWN_KEYS == frozenset(pipeline["properties"]["steps"]["items"]["properties"])


def test_a_key_of_the_schema_is_not_reported_as_unknown():
    # kills: the loader warning "unknown key" on inputs/outputs/shape/records/invariants, which the schema accepts
    items = _schema()["properties"]["pipeline"]["properties"]["steps"]["items"]["properties"]
    for key in sorted(set(items) - {"name", "type"}):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                PipelineStep.from_dict({"type": "sleep", "name": "s", key: items[key].get("default")})
            except Exception:  # a value of the wrong type for the step is not what this test is about
                continue
        assert not [w for w in caught if "unknown key" in str(w.message)], key


def test_description_of_a_step_and_version_of_a_pipeline_pass_the_schema():
    # kills: the schema refusing keys the loader reads (pipeline version, step description)
    import jsonschema

    doc = {"pipeline": {"name": "p", "version": "v2", "steps": [{"type": "sleep", "description": "wait"}]}}
    jsonschema.Draft7Validator(_schema()).validate(doc)
    assert PipelineConfig.from_dict(doc["pipeline"]).version == "v2"
