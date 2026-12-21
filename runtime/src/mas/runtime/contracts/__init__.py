#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plugin contracts — Mealy hook Protocols and capability/governance taxonomy."""

from mas.runtime.contracts.base import (
    BasePlugin,
    CapabilityContract,
    PolicyViolation,
)
from mas.runtime.contracts.cm_factory import CMFactory
from mas.runtime.contracts.context_contract import (
    ContextContract,
    ContextPart,
    ContextPlacement,
    ContextProvenance,
    ContextResolver,
)
from mas.runtime.contracts.context_manager_contract import ContextManagerContract
from mas.runtime.contracts.memory_contract import MemoryContract
from mas.runtime.contracts.protocols import (
    ContextHost,
    DesignPatternContract,
    DesignPatternPlugin,
    EngineContract,
    HitlResponder,
    MealyPlugin,
)
from mas.runtime.contracts.summarizer_contract import SummarizerContract
from mas.runtime.contracts.tool_contract import (
    ToolContract,
    ToolResultEnvelope,
    invoke_call_tool,
    overlay_tool_advertise,
    tool_fixture,
)

__all__ = [
    "BasePlugin",
    "CMFactory",
    "CapabilityContract",
    "ContextContract",
    "ContextHost",
    "ContextManagerContract",
    "ContextPart",
    "ContextPlacement",
    "ContextProvenance",
    "ContextResolver",
    "DesignPatternContract",
    "DesignPatternPlugin",
    "EngineContract",
    "HitlResponder",
    "MealyPlugin",
    "MemoryContract",
    "PolicyViolation",
    "SummarizerContract",
    "ToolContract",
    "ToolResultEnvelope",
    "invoke_call_tool",
    "overlay_tool_advertise",
    "tool_fixture",
]
