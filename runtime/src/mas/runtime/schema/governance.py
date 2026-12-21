#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance action algebra — the actions a verdict can take."""

from __future__ import annotations

from enum import Enum


class GovernanceAction(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    TERMINATE = "TERMINATE"
    HITL = "HITL"
    LOG = "LOG"
    MODIFY = "MODIFY"
    SKIP = "SKIP"
    RETRY = "RETRY"
    BLACKLIST = "BLACKLIST"
    BACKTRACK = "BACKTRACK"
