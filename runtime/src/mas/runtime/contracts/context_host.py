#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``context_host``: what the driver and the session ask of the object that holds the conversation.

The context host keeps the transcript of the session, the working memory of the turn in progress and the archive. The
driver gives it the kernel's request to assemble (``complete``), tells it a turn started or ended and copies the facts
a step logged into it (``project``); the session saves and restores its state as a value (``export_state`` /
``import_state``) and never looks inside. Nothing in the driver, the session or the kernel imports an implementation:
an implementation is a ``context_host`` plugin, loaded by name from the registry.

The conversation buffer a persistent agent keeps from turn to turn is held in a :class:`ConversationMemory` that the
implementation ships with its host (a delegated sub-agent reads it again on its next call).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, runtime_checkable

from mas.runtime.contracts.session_handles import SessionHandles

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from mas.runtime.schema.egress import RequestCtxAssembly
    from mas.runtime.schema.ingress import CtxAssemblyComplete

PLUGIN_TYPE = "context_host"

CAPABILITIES = frozenset({"archive", "persistent_working_memory", "shallow_checkpoint"})

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "archive_dir": {"type": "string"},
        "store_ref": {"type": ["string", "object"]},
        "archive_watermark_bytes": {"type": "integer", "minimum": 0},
        "archive_max_bytes": {"type": "integer", "minimum": 0},
        "archive_on_overflow": {"enum": ["trim", "error"]},
        "checkpoint_portability": {"enum": ["self_contained", "shallow"]},
    },
}


class ContextHostError(Exception):
    """A context host could not do what it was asked; the base of the errors it raises on purpose."""


class ArchiveFull(ContextHostError):
    """A chunk would take the archive past ``mas_ctl.archive.max_bytes`` and ``on_overflow`` is ``error``."""


@dataclass
class WorkingMemorySnapshot:
    """The conversation buffer of one agent of one session: what ``export_state`` gives and ``import_state`` takes.

    A value: ``turn_history`` and ``committed_messages`` are what the agent said and heard, ``working_messages`` is
    the tool rounds of the turn in progress. ``frozen`` and ``version`` belong to the memory that stores it."""

    turn_history: list[tuple[str, str]] = field(default_factory=list)
    committed_messages: list[dict[str, Any]] = field(default_factory=list)
    conversation_chunks: dict[str, Any] | None = None
    working_messages: list[dict[str, Any]] = field(default_factory=list)
    open_tool_call_id: str = ""
    synced_tool_result_cids: list[int] = field(default_factory=list)
    frozen: bool = False
    version: int = 0


@dataclass
class WorkingMemoryConfig:
    """Mirrors ``spec.working_memory`` on the manifest, attached to ``RuntimeInstance.working_memory``.

    Kept as a nested object so the manifest field and the runtime attribute read the same way:
    ``working_memory.persistent`` on both sides."""

    persistent: bool = True


@runtime_checkable
class ConversationMemory(Protocol):
    """Per session, per agent: the saved :class:`WorkingMemorySnapshot` and its form in a checkpoint."""

    def get(self, session_id: str, agent_id: str) -> WorkingMemorySnapshot | None: ...

    def put(self, session_id: str, agent_id: str, snapshot: WorkingMemorySnapshot) -> None: ...

    def drop(self, session_id: str, agent_id: str) -> None: ...

    def freeze_session(self, session_id: str) -> int: ...

    def export_session(self, session_id: str) -> list[dict[str, Any]]: ...

    def restore_session(self, session_id: str, entries: list[dict[str, Any]]) -> None: ...


@runtime_checkable
class ContextHost(Protocol):
    """The holder of the conversation of one agent."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    CAPABILITIES: ClassVar[frozenset[str]]

    # The handles of the session this host serves: the session puts its own here.
    handles: SessionHandles

    def complete(self, request: RequestCtxAssembly) -> CtxAssemblyComplete:
        """Answer a request to assemble the context of a call; the answer carries the request's ``collect_id``."""
        ...

    def note_user_input(self, text: str, content: Any = None) -> None: ...

    async def note_agent_response(self, text: str) -> None: ...

    def project(self, rows: Sequence[Any] | None) -> None:
        """Copy the rows a step added to the ledger into the working memory. The same rows twice add nothing."""
        ...

    def reset_conversation(self) -> None:
        """Forget the turns and the working memory; keep what was kept with ``keep_context``."""
        ...

    def keep_context(self, text: str) -> None: ...

    def export_state(self) -> WorkingMemorySnapshot:
        """The conversation buffer as a value that shares nothing mutable with the host."""
        ...

    def import_state(self, state: WorkingMemorySnapshot) -> None:
        """Replace the conversation buffer with ``state``."""
        ...

    def clear_state(self) -> None:
        """Start the conversation buffer empty (the system prompt stays)."""
        ...

    def bind_state(self, registry: Any, *, agent_id: str) -> None:
        """Declare the maps the host and its plugins keep into the session registry."""
        ...


class NoContextHost(ContextHostError):
    """No ``context_host`` plugin is installed, so no host can be built."""


def new_context_host(**fields: Any) -> ContextHost:
    """A host of the default ``context_host`` plugin of the registry, with ``fields`` set (see ``PARAMS_SCHEMA``).

    The implementation is loaded by name: the driver, the session and the kernel know the contract only."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    name = registry.default_for(PLUGIN_TYPE)
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        raise NoContextHost(
            f"no {PLUGIN_TYPE} plugin is installed (default {name!r}); install a library that ships one"
        )
    return variant.load_class()(**fields)
