#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory Contract - Memory read/write interface.

Paper Reference: Section 4.3 - "State Contract (Shared Context)"

The Memory Contract provides:
1. Read/write semantics with provenance
2. Conflict resolution for concurrent access
3. Memory type abstraction (episodic, semantic, procedural)
4. Versioning and consistency guarantees

This enables:
- Stateful governance policies ("reject if no user consent recorded")
- Memory portability across frameworks
- Provenance tracking (who wrote what, when)
- Shared context in multi-agent systems

Hook Usage:
- pre_memory_store: Intercept BEFORE writing memory
- post_memory_store: Audit AFTER memory written

Implementations live in library packages (``MemoryProviderPlugin``,
``SemanticMemoryPlugin``).

Memory Types:
- episodic: Conversation history, events, traces
- semantic: Facts, knowledge, embeddings
- procedural: Skills, workflows, patterns

Architecture Note:
    Memory is part of the State Contract in the paper. We separate it
    into a distinct interface for implementation clarity while maintaining
    the same hook-based governance guarantees.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from mas.runtime.contracts.base import CapabilityContract  # L3->L3

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Working-memory retention model (M6)
# ---------------------------------------------------------------------------


@dataclass
class RetentionPolicy:
    """Declarative retention policy for a working-memory item.

    Governs *why* an item stays in or is dropped from assembled context.
    """

    max_age_s: Optional[float] = None
    min_score: Optional[float] = None
    prefer_type: Optional[str] = None  # "semantic" | "episodic" | "procedural"
    pinned: bool = False

    def evaluate(self, age_s: Optional[float], score: Optional[float]) -> str:
        """Return a verdict: 'retain', 'stale', 'low_score', or 'policy_pin'."""
        if self.pinned:
            return "policy_pin"
        if self.max_age_s is not None and age_s is not None and age_s > self.max_age_s:
            return "stale"
        if self.min_score is not None and score is not None and score < self.min_score:
            return "low_score"
        return "retain"


# ---------------------------------------------------------------------------
# Memory binding: where one named memory of one agent lives
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryBinding:
    """What a backend is built from: the agent, the name the agent gave the memory, and the address.

    ``plugin`` names the backend (its name or URN) when the row says so; else the scheme of ``url`` (``sqlite:``,
    ``acme://host/spaces/ID``) chose it. ``url`` may be empty for a backend that needs no address. The rest is the
    backend's own to read. ``secret`` is a ``SecretRef`` (never a value), ``params`` the other fields of the
    ``bind.memory`` row. A backend reads nothing else: not the agent spec, not the environment.
    """

    name: str
    agent_id: str
    url: str = ""
    plugin: str = ""
    secret: Any = field(default=None, repr=False)
    params: Mapping[str, Any] = field(default_factory=dict, repr=False)


# ---------------------------------------------------------------------------
# Memory contract
# ---------------------------------------------------------------------------


class MemoryContract(CapabilityContract):
    contract_id = "memory"
    """Base interface for memory access using hooks.
    
    All memory operations MUST go through these hooks to ensure:
    - Provenance (who wrote what, when)
    - Consistency (conflict resolution)
    - Governance (access control, quotas)
    - Observability (track memory usage)
    
    Subclasses MUST implement read_memory() and write_memory(); delete_memory() is for a backend that can delete.
    """

    @classmethod
    def from_binding(cls, binding: MemoryBinding) -> "MemoryContract":
        """Build the backend for one bound memory. A backend that can be named by a URL implements it.

        Optional operations a backend may add, found by the host when present: ``write_many(payloads)`` (a faster
        load of a batch, same answer as ``write_memory``) and ``close()`` (release a client when the session ends).
        """
        raise NotImplementedError(f"{cls.__name__} must implement from_binding() to be bound by URL")

    def read_memory(self, memory_type: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Read from memory store.

        Args:
            memory_type: Type of memory ("episodic", "semantic", "procedural")
            query: Query parameters:
                {
                    "agent_id": str (optional),
                    "session_id": str (optional),
                    "limit": int (optional),
                    "filters": dict (optional),
                    "search": str (optional, for semantic search)
                }

        Returns:
            Memory query result:
            {
                "status": "ok" | "error",
                "items": [
                    {
                        "key": "memory_id",
                        "content": <data>,
                        "metadata": {
                            "created_at": <timestamp>,
                            "created_by": <agent_id>,
                            "version": <int>
                        }
                    },
                    ...
                ],
                "count": int,
                "has_more": bool
            }

            ``has_more`` is true when ``limit`` cut the answer. A store that fails answers with a status that is not
            ``ok`` (or raises); it never answers ``ok`` with no items, which reads as an empty memory.

        Raises:
            NotImplementedError: Must be implemented by subclass
        """
        raise NotImplementedError(f"{self.__class__.__name__} must implement read_memory()")

    def write_memory(self, memory_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Write to memory store.

        This method is called WITHIN the hook pipeline:
        1. pre_memory_store hook fires (validation, quotas)
        2. write_memory() executes (actual write)
        3. post_memory_store hook fires (audit logging)

        Args:
            memory_type: Type of memory ("episodic", "semantic", "procedural")
            payload: Data to store:
                {
                    "key": str (memory identifier),
                    "content": Any (data to store),
                    "metadata": dict (optional, provenance)
                }

        Returns:
            Write confirmation:
            {
                "status": "ok" | "error",
                "key": str (memory identifier),
                "version": int (version number after write)
            }

            Writing a key that exists replaces it and moves the version on. A write is acknowledged (``ok``) only
            when the content can be read by a search, even if the store indexes in the background: a read after a
            write finds it. A content the store cannot keep whole is refused with an error status, never cut.

        Raises:
            NotImplementedError: Must be implemented by subclass
        """
        raise NotImplementedError(f"{self.__class__.__name__} must implement write_memory()")

    def delete_memory(self, memory_type: str, key: str) -> Dict[str, Any]:
        """Delete one item by its key.

        Returns:
            ``{"status": "ok", "key": str, "deleted": bool}``. ``deleted`` is false when no item had the key: deleting
            what is not there is not an error, and deleting twice answers the same as once. Afterwards a search no
            longer finds the item, and the other items are untouched. The same key can be written again.

            A backend that cannot delete does not override this; a memory bound to it offers no ``forget`` tool that
            works, and the kit does not ask it.

        Raises:
            NotImplementedError: The backend cannot delete.
        """
        raise NotImplementedError(f"{self.__class__.__name__} must implement delete_memory()")

    # Hook methods (optional overrides)

    def pre_memory_store(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """Hook called BEFORE storing memory.

        Override this to implement:
        - Memory quotas (size limits)
        - Access control (who can write where)
        - Conflict detection (versioning checks)
        - Content validation (schema checks)

        Args:
            context: {
                "memory_type": str,
                "payload": dict,
                "agent_id": str,
            }

        Returns:
            Modified context (or raise exception to block)
        """
        return context

    def post_memory_store(self, context: Dict[str, Any]) -> Dict[str, Any]:
        """Hook called AFTER storing memory.

        Override this to implement:
        - Audit logging (record writes)
        - Cache invalidation
        - Replication triggers
        - Event notifications

        Args:
            context: {
                "memory_type": str,
                "payload": dict,
                "result": dict,
                "agent_id": str,
            }

        Returns:
            Modified context
        """
        return context
