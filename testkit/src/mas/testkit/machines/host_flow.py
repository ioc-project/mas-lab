#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The inbox host of an agent, from its spec (``host_flow.yaml`` in the runtime), with the queue capped for the walk."""

from __future__ import annotations

from mas.testkit.machines.model import load

BOUND = 2


def build(bound: int = BOUND):
    """The spec with a queue of at most ``bound`` messages."""
    return load("host_flow").bounded(bound)


MACHINE = build()
