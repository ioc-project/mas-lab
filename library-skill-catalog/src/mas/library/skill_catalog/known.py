#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Load the table of known skill sources. No network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.runtime.spec.yaml_errors import safe_yaml_load


def package_root() -> Path:
    here = Path(__file__).resolve().parent
    for parent in [here, *here.parents]:
        if (parent / "library.yaml").is_file() and (parent / "sources.yaml").is_file():
            return parent
        if (parent / "library.yaml").is_file():
            return parent
    return here


def known_sources() -> list[dict[str, Any]]:
    path = Path(__file__).resolve().parent / "sources.yaml"
    if not path.is_file():
        path = package_root() / "sources.yaml"
    data = safe_yaml_load(path.read_text(encoding="utf-8"), source=str(path)) or {}
    rows = data.get("sources") if isinstance(data, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]
