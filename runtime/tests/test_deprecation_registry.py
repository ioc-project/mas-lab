#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The deprecation registry: every row is well formed, and none outlives its removal version."""

from __future__ import annotations

import logging
from importlib.metadata import version
from pathlib import Path

import pytest
from mas.runtime.deprecation import (
    DEPRECATIONS,
    deprecation_message,
    reset_deprecation_warnings,
    warn_deprecated_once,
)
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def test_rows_are_well_formed() -> None:
    for key, row in DEPRECATIONS.items():
        assert row.id == key
        assert row.what and row.replacement
        assert row.area in {"flag", "manifest", "plugin", "api", "lab"}, key
        assert Version(row.since)
        if row.removal is not None:
            assert Version(row.removal) > Version(row.since), f"{key} is removed before it is deprecated"


def test_docs_paths_exist() -> None:
    for key, row in DEPRECATIONS.items():
        if row.docs:
            assert (ROOT / "docs" / row.docs.partition("#")[0]).is_file(), f"{key}: no docs/{row.docs}"


def test_no_row_outlives_its_removal_version() -> None:
    """Reaching a row's removal version means: delete the old code, the row and its tests."""
    current = Version(version("mas-lab-runtime"))
    due = [key for key, row in DEPRECATIONS.items() if row.removal and current >= Version(row.removal)]
    assert not due, f"installed {current}: remove the code and the row for {due}"


def test_warning_names_the_replacement_and_both_versions(caplog: pytest.LogCaptureFixture) -> None:
    reset_deprecation_warnings()
    with caplog.at_level(logging.WARNING, logger="mas.runtime"):
        warn_deprecated_once("flag.bind", "Seen once.")
        warn_deprecated_once("flag.bind", "Seen once.")
    assert len(caplog.records) == 1
    text = caplog.records[0].getMessage()
    assert "--bind" in text and "Use --connect" in text and "since 0.3" in text and "removed in 0.5" in text


def test_a_kept_row_says_it_has_no_removal() -> None:
    assert "removed in" not in deprecation_message("manifest.workflow.delegates-to")


def test_unknown_id_is_a_bug() -> None:
    with pytest.raises(KeyError):
        deprecation_message("no.such.thing")


def _deprecated_schema_nodes() -> list[tuple[str, dict]]:
    import yaml

    found: list[tuple[str, dict]] = []

    def walk(node: object, where: str) -> None:
        if isinstance(node, dict):
            if node.get("deprecated") is True:
                found.append((where, node))
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{where}[{index}]")

    for path in sorted((ROOT / "docs" / "schemas").rglob("*.yaml")):
        walk(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    return found


def test_every_deprecated_schema_property_names_a_registry_row() -> None:
    nodes = _deprecated_schema_nodes()
    assert nodes, "the schemas mark nothing deprecated: the walk is broken"
    for where, node in nodes:
        assert node.get("x-deprecation") in DEPRECATIONS, f"{where}: add x-deprecation: <registry id>"


def test_every_x_deprecation_sits_on_a_deprecated_property() -> None:
    import yaml

    def ids(node: object, where: str, out: list[tuple[str, dict]]) -> None:
        if isinstance(node, dict):
            if "x-deprecation" in node:
                out.append((where, node))
            for key, value in node.items():
                ids(value, f"{where}.{key}", out)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                ids(value, f"{where}[{index}]", out)

    tagged: list[tuple[str, dict]] = []
    for path in sorted((ROOT / "docs" / "schemas").rglob("*.yaml")):
        ids(yaml.safe_load(path.read_text(encoding="utf-8")), path.name, tagged)
    for where, node in tagged:
        assert node.get("deprecated") is True, where
