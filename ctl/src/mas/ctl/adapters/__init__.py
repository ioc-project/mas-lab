#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Protocol adapters — stdin/REST/WS terminators producing Σ_in."""

from mas.ctl.adapters.checkpoint import (
    CheckpointStore,
    HybridCheckpointStore,
    InMemoryCheckpointStore,
    JsonCheckpointStore,
)
from mas.ctl.adapters.hitl_terminal import HitlTerminal, ScriptedHitlTerminal
from mas.ctl.adapters.memory_seed import MemorySeed, MemorySeedLoader, seed_memories

__all__ = [
    "CheckpointStore",
    "HitlTerminal",
    "HybridCheckpointStore",
    "JsonCheckpointStore",
    "InMemoryCheckpointStore",
    "MemorySeed",
    "MemorySeedLoader",
    "ScriptedHitlTerminal",
    "seed_memories",
]
