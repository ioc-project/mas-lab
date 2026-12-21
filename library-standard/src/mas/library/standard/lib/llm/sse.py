#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One line of a server-sent-events stream, read as the JSON object it carries."""

from __future__ import annotations

import json
from typing import Any


def sse_event(raw_line: Any, *, bare: bool = False) -> dict[str, Any] | None:
    """The JSON object of a ``data:`` line; ``None`` for another line, ``[DONE]`` or a payload that is no object.

    With ``bare`` a line with no ``data:`` prefix is read as the payload itself (a stream of JSON lines).
    """
    line = raw_line if isinstance(raw_line, str) else raw_line.decode("utf-8", "replace")
    if line.startswith("data:"):
        line = line[len("data:") :]
    elif not bare:
        return None
    line = line.strip()
    if not line or line == "[DONE]":
        return None
    try:
        event = json.loads(line)
    except (TypeError, ValueError):
        return None
    return event if isinstance(event, dict) else None
