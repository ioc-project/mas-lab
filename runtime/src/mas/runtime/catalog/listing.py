#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Helpers catalog sources call when they page locally."""

from __future__ import annotations

from mas.runtime.catalog.errors import NotFound


def page_start(cursor: str | None) -> int:
    """Integer page offset minted by sources that page locally. Opaque cursors are refused."""
    text = str(cursor or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    raise NotFound("cursor is not a page offset")
