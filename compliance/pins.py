#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Load compliance/pins.yaml. No network."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PINS_PATH = ROOT / "compliance" / "pins.yaml"


@dataclass(frozen=True)
class Pin:
    name: str
    kind: str
    pinned: str
    source: str
    revisions: tuple[str, ...] = ()


def load_pins(path: Path | None = None) -> list[Pin]:
    document = yaml.safe_load((path or PINS_PATH).read_text(encoding="utf-8")) or {}
    rows = document.get("pins") if isinstance(document, dict) else []
    out: list[Pin] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        revisions = row.get("revisions") or []
        out.append(
            Pin(
                name=str(row.get("name") or ""),
                kind=str(row.get("kind") or ""),
                pinned=str(row.get("pinned") or ""),
                source=str(row.get("source") or ""),
                revisions=tuple(str(item) for item in revisions),
            )
        )
    return out


def pin_named(name: str, path: Path | None = None) -> Pin:
    for item in load_pins(path):
        if item.name == name:
            return item
    raise KeyError(f"no pin named {name!r}")
