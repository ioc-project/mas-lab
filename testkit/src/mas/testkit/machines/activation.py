#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The activation slot, from its spec (``activation.yaml`` in the runtime), with its counters capped for the walk."""

from __future__ import annotations

from mas.testkit.machines.model import load

BOUND = 2


def build(bound: int = BOUND):
    """The spec with both counters, and the limit of a delegation, capped at ``bound``."""
    return load("activation").bounded(bound)


MACHINE = build()
