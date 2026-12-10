#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The call id of one operation interval: the one place it is made."""

from __future__ import annotations

import uuid


def interval_call_id(table: dict[tuple[int, str], str], correlation_id: int, op: str) -> str:
    """The id of the (correlation_id, op) interval in ``table``: made once, so its start and end carry the same one."""
    key = (correlation_id, op)
    if key not in table:
        table[key] = str(uuid.uuid4())
    return table[key]
