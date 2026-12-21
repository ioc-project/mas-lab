#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas.library_catalog``: the ``library.yaml`` read and the manifest entries it names."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.library_catalog import load_library_manifest, resolve_manifest_entry


def testload_library_manifest_missing_returns_empty(tmp_path: Path) -> None:
    assert load_library_manifest(tmp_path) == {}


def testload_library_manifest_parse_error_raises(tmp_path: Path) -> None:
    (tmp_path / "library.yaml").write_text("::: not: valid: yaml: [", encoding="utf-8")
    # A present-but-malformed manifest is a hard config error, not a silent {}.
    with pytest.raises(ValueError, match="Failed to parse library manifest"):
        load_library_manifest(tmp_path)


def testload_library_manifest_non_mapping_raises(tmp_path: Path) -> None:
    (tmp_path / "library.yaml").write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must be a mapping"):
        load_library_manifest(tmp_path)


def testresolve_manifest_entry_rejects_blank(tmp_path: Path) -> None:
    assert resolve_manifest_entry(tmp_path, "") is None
    assert resolve_manifest_entry(tmp_path, "   ") is None
    assert resolve_manifest_entry(tmp_path, 123) is None  # type: ignore[arg-type]


def testresolve_manifest_entry_missing_target(tmp_path: Path) -> None:
    assert resolve_manifest_entry(tmp_path, "nope") is None
