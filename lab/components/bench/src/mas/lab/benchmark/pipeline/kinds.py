#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Reserved telemetry envelope kinds (lifecycle, artifacts, control)."""

from __future__ import annotations

LIFECYCLE_PREFIX = "run."
ARTIFACT_PREFIX = "artifact."
CONTROL_PREFIX = "control."
SCOPE_PREFIX = "scope."

CONTROL_KINDS = frozenset(
    {
        "control.structure",
        "control.context",
        "control.inspect",
        "control.hitl",
        "control.ack",
    }
)

LIFECYCLE_KINDS = frozenset(
    {
        "run.started",
        "run.attempt_reset",
        "run.terminal",
    }
)


def is_control_kind(kind: str) -> bool:
    return str(kind or "").startswith(CONTROL_PREFIX)


def is_lifecycle_kind(kind: str) -> bool:
    return str(kind or "").startswith(LIFECYCLE_PREFIX)
