#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract registry — canonical re-exports ."""

from __future__ import annotations

from mas.runtime.contracts.context_host import ContextHost
from mas.runtime.contracts.engine import EngineContract
from mas.runtime.contracts.hitl_responder import HitlResponder
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin, MealyPlugin

# Stable aliases (doc / schema IDs)
DesignPatternContract = MealyPlugin

__all__ = [
    "ContextHost",
    "DesignPatternContract",
    "DesignPatternPlugin",
    "EngineContract",
    "HitlResponder",
    "MealyPlugin",
]
