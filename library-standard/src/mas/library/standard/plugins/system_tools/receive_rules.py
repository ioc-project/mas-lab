#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which receive API a spec names, and whether it queues messages for the model."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

QUEUEING = frozenset({"inbox", "hybrid", "tool", "priority"})


def receive_type(spec: Mapping[str, Any]) -> str:
    communication = spec.get("communication") if isinstance(spec, Mapping) else None
    raw = communication.get("receive_api") if isinstance(communication, Mapping) else None
    if isinstance(raw, Mapping):
        raw = raw.get("type")
    return str(raw or "").strip()


def queues_messages(spec: Mapping[str, Any]) -> bool:
    """True when the agent names a receive API plugin that queues messages for the model to see."""
    return receive_type(spec) in QUEUEING
