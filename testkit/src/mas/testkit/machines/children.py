#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The children of an agent, from its spec (``children.yaml``), with the budget capped for the walk."""

from __future__ import annotations

from mas.testkit.machines.model import load

BOUND = 3


def build(bound: int = BOUND):
    """The spec with the counters (and the budget) capped at ``bound``."""
    return load("children").bounded(bound)


MACHINE = build()
