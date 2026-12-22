#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The advertised fields of a tool are written four times: tool.schema.yaml, ``ToolSpec``, the ``ToolContract``
accessors and the advertise entry. These tests tie the first three together, so a field added to one without the
others fails here."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import yaml
from mas.library.standard.lib.tool_document import ToolSpec
from mas.runtime.contracts.tool_contract import ToolContract

SCHEMA = Path(__file__).resolve().parents[2] / "docs" / "schemas" / "runtime" / "tool.schema.yaml"

#: Fields of the manifest ``spec`` that a ToolContract subclass does not answer with an accessor: the call name is
#: ``metadata.name``, and these are read from the manifest by the code that needs them.
NO_ACCESSOR = {"events", "execution_mode", "impl", "probe", "result_mode", "returns", "tool_category"}
#: Accessors whose field has another name.
RENAMED = {"get_parameters_schema": "parameters"}
#: In the schema, and read from the manifest dict by the health-probe layer, not carried by ``ToolSpec``.
NOT_IN_TOOLSPEC = {"probe"}


def _spec_fields() -> set[str]:
    schema = yaml.safe_load(SCHEMA.read_text(encoding="utf-8"))
    return set(schema["properties"]["spec"]["properties"])


def _accessors() -> dict[str, str]:
    """``{accessor name: the spec field it answers}`` for every ``get_*`` and ``is_*`` of ToolContract."""
    out = {}
    for name in dir(ToolContract):
        if name == "get_name" or not name.startswith(("get_", "is_")) or not callable(getattr(ToolContract, name)):
            continue
        out[name] = RENAMED.get(name, name.split("_", 1)[1])
    return out


def test_toolspec_carries_the_fields_of_the_schema():
    assert {f.name for f in dataclasses.fields(ToolSpec)} == _spec_fields() - NOT_IN_TOOLSPEC


def test_every_accessor_of_toolcontract_answers_a_field_of_the_schema():
    unknown = {name: field for name, field in _accessors().items() if field not in _spec_fields()}
    assert not unknown, f"accessors with no field in tool.schema.yaml: {unknown}"


def test_every_field_of_the_schema_has_an_accessor_or_says_why_not():
    answered = set(_accessors().values())
    missing = _spec_fields() - answered - NO_ACCESSOR
    assert not missing, f"fields of tool.schema.yaml with no ToolContract accessor: {sorted(missing)}"
    assert not (NO_ACCESSOR & answered), "a field listed as having no accessor has one"
