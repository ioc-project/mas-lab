#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What governance answers at the chokepoint for a call that is about to leave.

What an answer does to the kernel is the table ``verdict`` of ``kernel.yaml`` (carried out in ``egress_gate``); the peer
states move by events of ``peers.yaml``.
"""

from __future__ import annotations

from enum import Enum


class GovDecision(str, Enum):
    """M_gov plugin contract output at egress chokepoint."""

    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    TERMINATE = "TERMINATE"
    HITL = "HITL"
    SKIP = "SKIP"
    RETRY = "RETRY"
    LOG = "LOG"
    MODIFY = "MODIFY"
    BLACKLIST = "BLACKLIST"
