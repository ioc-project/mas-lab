#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The default context host: the transcript, the working memory and the archive of one agent."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from mas.library.standard.lib.context.archive import ConversationChunkStore
from mas.library.standard.lib.context.plugin_collection import PluginCollection
from mas.library.standard.lib.context.working_memory_registry import shallow_maps
from mas.library.standard.lib.context.working_memory_store import WorkingMemoryStore
from mas.runtime.contracts.context_host import CAPABILITIES, PARAMS_SCHEMA, WorkingMemorySnapshot
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.kernel.state import QProduct
from mas.runtime.schema.egress import RequestCtxAssembly
from mas.runtime.schema.ingress import CtxAssemblyComplete
from mas.runtime.state.fields import PluginState, state_field


@dataclass
class AutoCtxAssembler(PluginState):
    """Immediately complete context assembly on REQUEST_CTX_ASSEMBLY."""

    PARAMS_SCHEMA: ClassVar[Any] = PARAMS_SCHEMA
    CAPABILITIES: ClassVar[frozenset[str]] = CAPABILITIES
    # What the session lends to the plugins around the host (ids, skills, control handles); the host never reads it.
    handles: SessionHandles = field(default_factory=SessionHandles, compare=False, repr=False)

    # The system prompt: manifest-derived chunks (built by the loader, never state) plus
    # what the session added. Only the additions travel in a checkpoint (``steer_context``).
    injected_context: list[str] = field(default_factory=list)
    # What the session added after the manifest chunks. ``steer_context`` goes with /reset;
    # ``kept_context`` (a skill the user activated) survives it.
    steer_context: list[str] = state_field(default_factory=list)
    kept_context: list[str] = state_field(default_factory=list)
    memory_seeds: list[tuple[str, str]] = field(default_factory=list)
    last_user_text: str = state_field("")
    last_user_content: Any = None
    turn_index: int = state_field(0)
    turn_history: list[tuple[str, str]] = field(default_factory=list)
    committed_messages: list[dict[str, Any]] = field(default_factory=list)
    conversation_chunks: ConversationChunkStore = field(default_factory=ConversationChunkStore)
    working_memory: WorkingMemoryStore = field(default_factory=WorkingMemoryStore)
    archive_dir: str = ""
    # The object_store plugin that keeps the archive (a plugin id, or {type, params}); with none, ``archive_dir``
    # names a folder (the ``filesystem`` store), and with neither the archive stays in memory.
    store_ref: Any = None
    archive_watermark_bytes: int | None = None
    archive_max_bytes: int | None = None
    archive_on_overflow: str = "trim"
    checkpoint_portability: str = "self_contained"
    manifest: dict[str, Any] | None = None
    pattern_plugin_id: str = "react@v1"
    runtime_params: dict[str, Any] = field(default_factory=dict)
    # Per-run dataset fixtures for mock tools; read via contracts.tool_fixture().
    tool_fixtures: Any = None
    q_product: QProduct | None = None
    observability: Any | None = None
    last_context_usage: dict[str, Any] | None = None
    context_usage_parts: list[dict[str, Any]] = field(default_factory=list)
    # What the token budget dropped from the last assembled prompt; empty when nothing (reset on every assembly).
    context_usage_trimmed: dict[str, Any] = field(default_factory=dict)
    # Per model: provider prompt tokens / estimated prompt tokens of its last call; the trim divides its budget by it.
    token_scales: dict[str, float] = field(default_factory=dict)
    # Compactions decided outside the assembler (a provider overflow); the next assembly records and clears them.
    compaction_notes: list[dict[str, Any]] = field(default_factory=list)
    # The model, window and reserve the last assembly resolved; the fold of history at the end of a turn uses them.
    assembly_model: dict[str, Any] | None = None
    # The summary of the older tool rounds of the live turn, with the working-memory rows it covers.
    in_turn_summary: dict[str, Any] | None = None
    _assembly_correlation_id: int = 0
    # PluginCollection holding ContextContract plugins (e.g. SkillCatalogPlugin).
    # collect_results("collect_context") is called by assemble_llm_messages() on
    # every pre-LLM assembly pass (v0.1 wiring for ctx_collect_execute FSM symbol).
    # Also serves as agent.registry for ContextAssemblerPlugin.attach_agent().
    plugin_collection: PluginCollection = field(default_factory=PluginCollection)
    _baseline_injected_context: list[str] | None = None

    def after_restore(self) -> None:
        """System prompt = what the loader built from the manifest, then the session's additions."""
        if self._baseline_injected_context is None:
            self.capture_baseline()
        self.injected_context = [*(self._baseline_injected_context or []), *self.kept_context, *self.steer_context]

    def keep_context(self, text: str) -> None:
        """Add *text* to the system prompt for good: a /reset keeps it, a checkpoint saves it."""
        self.injected_context.append(text)
        self.kept_context.append(text)

    def capture_baseline(self) -> None:
        """Snapshot manifest-derived system context for /reset."""
        self._baseline_injected_context = list(self.injected_context)

    def reset_conversation(self) -> None:
        """Clear turn history and working memory; restore baseline system prompt."""
        baseline = self._baseline_injected_context
        if baseline is not None:
            self.injected_context = [*baseline, *self.kept_context]
        self.steer_context.clear()
        self.turn_history.clear()
        self.committed_messages.clear()
        self.conversation_chunks = ConversationChunkStore()
        self.working_memory.clear()
        self.last_user_text = ""
        self.last_user_content = None
        self.turn_index = 0
        self.runtime_params = {}
        from mas.runtime.contracts.context_assembly import record_context_mutation

        record_context_mutation(
            self.observability,
            action="session_reset",
            committed_count=0,
            wm_count=0,
        )

    def project(self, rows: Sequence[Any] | None) -> None:
        """Copy the new rows of the log into the working memory, and say so to the observers of the context."""
        from mas.runtime.contracts.context_assembly import record_context_mutation

        extra = list(self.committed_messages or [])
        for row, call_id in self.working_memory.project_new(rows, extra_messages=extra, ctx=self):
            kind = str(getattr(row, "response_kind", "") or "")
            # The same events as before the copier: a tool call and a tool result. Assistant prose was never a mutation.
            if kind == "TOOL_RESULT":
                role, op, content = "tool", "TOOL_CALL", str(getattr(row, "text", "") or "")
            elif str(getattr(row, "next_step", "") or "") in {"TOOL_CALL", "PARALLEL_TOOL_CALLS"}:
                role, op, content = "assistant", "LLM_CALL", f"tool_call:{getattr(row, 'tool_name', '') or 'tool'}"
            else:
                continue
            record_context_mutation(
                self.observability,
                action="wm_append",
                turn_index=int(self.turn_index or 0),
                correlation_id=int(getattr(row, "correlation_id", 0) or 0),
                role=role,
                call_id=call_id,
                content=content,
                wm_count=len(self.working_memory.messages),
                committed_count=len(extra),
                op=op,
            )

    def export_state(self) -> WorkingMemorySnapshot:
        """The cross-turn conversation buffer as a value (a shallow copy: strings are shared)."""
        chunk_store = self.conversation_chunks
        chunks_dict = None
        if chunk_store.order or chunk_store.summary_chunk_id:
            chunks_dict = chunk_store.checkpoint_payload(str(self.checkpoint_portability or "self_contained"))
        memory = self.working_memory
        return WorkingMemorySnapshot(
            turn_history=list(self.turn_history),
            committed_messages=shallow_maps(self.committed_messages),
            conversation_chunks=chunks_dict,
            working_messages=shallow_maps(memory.messages),
            open_tool_call_id=str(memory._open_tool_call_id),
            synced_tool_result_cids=sorted(memory._synced_tool_result_cids),
        )

    def import_state(self, state: WorkingMemorySnapshot) -> None:
        """Replace the cross-turn conversation buffer with a saved one."""
        self.turn_history = list(state.turn_history)
        self.committed_messages = shallow_maps(state.committed_messages)
        self.conversation_chunks = ConversationChunkStore.from_dict(state.conversation_chunks)
        memory = self.working_memory
        memory.messages = shallow_maps(state.working_messages)
        memory._open_tool_call_id = state.open_tool_call_id
        memory._synced_tool_result_cids = set(state.synced_tool_result_cids)

    def clear_state(self) -> None:
        """Start the conversation buffer empty, for an agent that does not keep its memory (system prompt untouched)."""
        self.turn_history = []
        self.committed_messages = []
        self.conversation_chunks = ConversationChunkStore()
        self.working_memory.clear()

    def bind_state(self, registry: Any, *, agent_id: str) -> None:
        """Declare this host and the stateful plugins it holds into the session's state registry."""
        from mas.runtime.state.registry import KERNEL_KIND, bind_stateful

        if not registry.has("ctx"):
            registry.declare("ctx", self, owner="kernel", kind=KERNEL_KIND)
        for plugin in self.plugin_collection:
            bind_stateful(plugin, registry, agent_id=agent_id, kind="memory")

    def note_user_input(self, text: str, content: Any = None) -> None:
        from mas.runtime.contracts.context_assembly import record_context_mutation

        record_context_mutation(
            self.observability,
            action="turn_start",
            turn_index=self.turn_index + 1,
            wm_count=len(self.working_memory.messages),
            committed_count=len(self.committed_messages),
        )
        self.last_user_text = text
        self.last_user_content = content
        self.turn_index += 1
        self.working_memory.clear()
        record_context_mutation(
            self.observability,
            action="wm_clear",
            turn_index=self.turn_index,
            committed_count=len(self.committed_messages),
        )

    async def note_agent_response(self, text: str) -> None:
        from mas.runtime.contracts.context_assembly import record_context_mutation

        committed_before = len(self.committed_messages)
        if self.last_user_text or self.last_user_content is not None:
            user_content = self.last_user_text if self.last_user_content is None else self.last_user_content
            self.committed_messages.append({"role": "user", "content": user_content})
            self.turn_history.append((self.last_user_text, text))
            # A turn can now be finalized more than once (HITL pause, then
            # resume — see SessionController._finalize_turn): once the user
            # turn is committed, clear it so a second finalize of the SAME
            # turn doesn't re-append it. Safe within a turn's own multi-step
            # tool loop too, since note_agent_response only ever runs at
            # turn end/pause, never between a turn's own internal LLM calls.
            self.last_user_text = ""
            self.last_user_content = None
        if self.working_memory.messages:
            self.committed_messages.extend(self.working_memory.messages)
        if text.strip():
            last = self.committed_messages[-1] if self.committed_messages else {}
            from mas.runtime.contracts.content_types import text_of

            if not (last.get("role") == "assistant" and text_of(last.get("content")).strip() == text.strip()):
                self.committed_messages.append({"role": "assistant", "content": text})
        turn_messages = list(self.committed_messages[committed_before:])
        if turn_messages:
            self.conversation_chunks.append_turn(turn_messages)
            from mas.runtime.contracts.context_assembly import compact_committed_history

            await compact_committed_history(self)
        record_context_mutation(
            self.observability,
            action="turn_commit",
            turn_index=self.turn_index,
            content=text,
            committed_count=len(self.committed_messages),
            wm_count=len(self.working_memory.messages),
        )
        self.working_memory.clear()

    def record_assistant_tool_call(
        self,
        *,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        provider_state: dict[str, Any] | None = None,
    ) -> None:
        from mas.runtime.contracts.context_assembly import record_context_mutation

        self.working_memory.record_assistant_tool_call(
            call_id=call_id,
            tool_name=tool_name,
            arguments=arguments,
            provider_state=provider_state,
        )
        record_context_mutation(
            self.observability,
            action="wm_append",
            turn_index=self.turn_index,
            role="assistant",
            call_id=call_id,
            content=f"tool_call:{tool_name}",
            wm_count=len(self.working_memory.messages),
            committed_count=len(self.committed_messages),
        )

    def record_assistant_tool_calls(
        self,
        calls: list[tuple[str, str, dict[str, Any]]],
        provider_state: dict[str, Any] | None = None,
    ) -> None:
        self.working_memory.record_assistant_tool_calls(calls, provider_state=provider_state)

    def record_tool_result(
        self,
        *,
        call_id: str,
        content: str,
        chunk: dict[str, Any] | None = None,
        is_error: bool = False,
    ) -> None:
        from mas.runtime.contracts.context_assembly import record_context_mutation

        self.working_memory.record_tool_result(call_id=call_id, content=content, chunk=chunk, is_error=is_error)
        record_context_mutation(
            self.observability,
            action="wm_append",
            turn_index=self.turn_index,
            role="tool",
            call_id=call_id,
            content=content,
            wm_count=len(self.working_memory.messages),
            committed_count=len(self.committed_messages),
        )

    def record_assistant_message(self, content: str) -> None:
        self.working_memory.record_assistant_message(content)

    def complete(self, request: RequestCtxAssembly) -> CtxAssemblyComplete:
        # Memory seeds and the pattern's protocol lines are added by the
        # assembler on every LLM call (``system_context_lines``), not stored here.
        if request.operator_context:
            self.injected_context.append(request.operator_context)
            self.steer_context.append(request.operator_context)
        return CtxAssemblyComplete(collect_id=request.collect_id)
