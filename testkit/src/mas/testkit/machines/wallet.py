#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wallet behind the identity API, from its spec (``wallet.yaml``), with the identities capped for the walk."""

from __future__ import annotations

from mas.testkit.machines.model import load

HELD = 3


def build(held: int = HELD):
    """The spec with the counters (and the budget) capped at ``held``."""
    return load("wallet").bounded(held)


MACHINE = build()
