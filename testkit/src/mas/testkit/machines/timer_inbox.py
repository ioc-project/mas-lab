#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The timers of an agent's inbox, from its spec (``timer_inbox.yaml`` in the runtime)."""

from __future__ import annotations

from mas.testkit.machines.model import load

MACHINE = load("timer_inbox")
