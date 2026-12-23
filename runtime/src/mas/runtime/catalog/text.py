#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Sanitize catalog text that reaches the model. Same cap as a local skill description."""

from __future__ import annotations

DESCRIPTION_MAX = 1024


def cap_description(text: str) -> str:
    """Strip, drop NULs, and cap at the Agent Skills description limit."""
    cleaned = str(text or "").replace("\x00", "").strip()
    if len(cleaned) <= DESCRIPTION_MAX:
        return cleaned
    return cleaned[:DESCRIPTION_MAX]
