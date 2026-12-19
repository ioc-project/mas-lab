#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A parallel batch in which governance asks for a retry of one call, from its spec (``dp_batch_retry.yaml``)."""

from __future__ import annotations

from mas.testkit.machines.model import load

MACHINE = load("dp_batch_retry")
