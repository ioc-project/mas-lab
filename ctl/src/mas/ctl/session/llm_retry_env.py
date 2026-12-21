#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The job's ``MAS_LLM_HTTP_*`` settings as a param overlay for the llm retry layer."""

from __future__ import annotations

from typing import Any

from mas.runtime import settings


def llm_http_retry_overrides() -> dict[str, Any]:
    """Param overlay for the llm retry layer. Empty when the settings are unset."""
    out: dict[str, Any] = {}
    if raw := settings.get("MAS_LLM_HTTP_RETRIES"):
        out["max_attempts"] = max(1, int(raw) + 1)
    if raw := settings.get("MAS_LLM_HTTP_RETRY_BACKOFF"):
        out["backoff_s"] = max(0.05, float(raw))
        out["jitter"] = False
    return out
