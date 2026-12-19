#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A parallel batch of tool calls with one held for a human, from its spec (``dp_batch.yaml`` in the runtime)."""

from __future__ import annotations

from mas.testkit.machines.model import load

MACHINE = load("dp_batch")
