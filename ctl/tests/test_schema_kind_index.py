#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kind index is read from the schemas: a schema that states a kind is in it, and nothing else names a kind."""

from __future__ import annotations

import pytest
from mas.ctl.validate.schemas import (
    SCHEMA_ROOT,
    declared_kind,
    list_schema_kinds,
    schema_entries,
    schema_path_for_kind,
)
from mas.runtime.spec.source import cached_yaml_document

# The manifest schemas, by the name each goes by. Adding a schema with a kind means adding it here.
PINNED = {
    "agent": "runtime/agent.schema.yaml",
    "checkpoint": "checkpoint.schema.yaml",
    "config": "config.schema.yaml",
    "control": "runtime/control.schema.yaml",
    "dataset": "lab/dataset.schema.yaml",
    "deployment": "deployment.schema.yaml",
    "effective-bind": "effective-bind.schema.yaml",
    "experiment": "lab/experiment.schema.yaml",
    "flavour": "runtime/flavour.schema.yaml",
    "infra": "runtime/infra.schema.yaml",
    "lab": "lab/lab.schema.yaml",
    "lab-config": "lab/lab-config.schema.yaml",
    "library": "library.schema.yaml",
    "llm_model_catalog": "runtime/llm-model-catalog.schema.yaml",
    "mas": "runtime/mas.schema.yaml",
    "memory_seed": "memory-seed.schema.yaml",
    "overlay": "runtime/overlay.schema.yaml",
    "pipeline": "lab/pipeline.schema.yaml",
    "placement_plan": "placement-plan.schema.yaml",
    "prompt_bundle": "runtime/prompt_bundle.schema.yaml",
    "runtime_profile": "runtime-profile.schema.yaml",
    "tool": "runtime/tool.schema.yaml",
    "tool_bundle": "runtime/tool_bundle.schema.yaml",
    "workflow": "runtime/workflow.schema.yaml",
}


def test_the_index_is_the_pinned_list():
    assert {e.name: str(e.path.relative_to(SCHEMA_ROOT)) for e in schema_entries()} == PINNED
    assert list_schema_kinds() == sorted(PINNED)


def test_a_schema_that_states_a_kind_is_in_the_index():
    """A schema file with a ``properties.kind`` or an ``x-kind`` that the index does not hold fails here."""
    missing = []
    for pattern in ("*.schema.yaml", "runtime/*.schema.yaml", "lab/*.schema.yaml"):
        for path in sorted(SCHEMA_ROOT.glob(pattern)):
            doc = cached_yaml_document(path)
            states = "x-kind" in doc or "kind" in (doc.get("properties") or {})
            if states and path not in {e.path for e in schema_entries()}:
                missing.append(str(path.relative_to(SCHEMA_ROOT)))
    assert not missing


def test_every_stated_kind_finds_its_schema():
    for entry in schema_entries():
        for kind in (entry.name, *entry.kinds):
            assert schema_path_for_kind(kind) == entry.path, kind
            assert declared_kind({"kind": kind}) == entry.name, kind


@pytest.mark.parametrize("spelling", ["tool_bundle", "tool-bundle", "ToolBundle", "toolbundle"])
def test_a_kind_is_one_kind_however_it_is_spelled(spelling):
    assert schema_path_for_kind(spelling) == SCHEMA_ROOT / "runtime/tool_bundle.schema.yaml"


def test_infra_kinds_share_the_infra_schema():
    for kind in ("LLMProxy", "ToolRegistry", "Application", "InfraBundle", "Sandbox", "Stack"):
        assert declared_kind({"kind": kind}) == "infra", kind


def test_shape_decides_the_documents_without_a_kind():
    assert declared_kind({"experiment": {}}) == "experiment"
    assert declared_kind({"pipeline": {}}) == "pipeline"
    assert declared_kind({"lab": {}}) == "lab-config"
    assert declared_kind({"spec": {}}) is None
    assert declared_kind({"kind": "NoSuchKind"}) is None
