#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Built-in gather over sealed child artifacts (fan-in at item/scenario/experiment)."""

from __future__ import annotations

from typing import Any, Iterable


def gather_records(
    children: Iterable[Iterable[dict[str, Any]]],
    *,
    annotate: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Concatenate child record lists. Same row identity as ``gather_level``."""
    extra = {k: v for k, v in (annotate or {}).items() if v not in (None, "")}
    out: list[dict[str, Any]] = []
    for rows in children:
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            for key, value in extra.items():
                if key not in item:
                    item[key] = value
            out.append(item)
    return out
