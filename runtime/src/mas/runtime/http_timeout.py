#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one http timeout rule: a timeout the spec sets, else the transport budget.

MAS Lab sets no run limit of its own. An http client still needs a finite wait to connect and between bytes, or a
dead peer hangs the process: that is the transport budget below (the values of the common client SDKs). A spec that sets
a ``timeout`` replaces the whole budget with that one number.
"""

from __future__ import annotations

import httpx

CONNECT_TIMEOUT_S = 30.0
READ_TIMEOUT_S = 300.0


def http_timeout(seconds: float | None) -> httpx.Timeout:
    """``httpx.Timeout`` for a client: ``seconds`` for every phase when set, else 30 s to connect and 300 s to read."""
    if seconds is None:
        return httpx.Timeout(CONNECT_TIMEOUT_S, read=READ_TIMEOUT_S)
    return httpx.Timeout(float(seconds))
