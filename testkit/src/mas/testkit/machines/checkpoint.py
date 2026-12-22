#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What outlives a turn, from its spec (``checkpoint.yaml``), with the ids capped for the walk."""

from __future__ import annotations

from mas.testkit.machines.model import load

IDS = 3


def build(ids: int = IDS):
    """The spec with the counters capped at ``ids``."""
    return load("checkpoint").bounded(ids)


MACHINE = build()
