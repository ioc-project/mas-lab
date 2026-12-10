#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Session controller — ctl drives runtime via Σ_in; shared by stdout and curses UI."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from mas.ctl.session.exchange_log import (
    CliTraceExchangePlugin,
    TraceFormatOptions,
)
from mas.ctl.session.turn_guard import TurnGuard
from mas.ctl.ui.display import ConversationDisplay
from mas.runtime.aio import settle
from mas.runtime.boundary.agentcomm.protocol import bound_context, bound_session
from mas.runtime.boundary.context.working_memory_registry import (
    WorkingMemoryRegistry,
    get_working_memory_registry,
    sync_working_memory_in,
    sync_working_memory_out,
)
from mas.runtime.boundary.control.contract import SessionBusy, SessionPaused
from mas.runtime.boundary.obs.exchange_plugin import ExchangePlugin
from mas.runtime.driver.driver import DriverTrace, ExchangeRecord
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.mocks import AutoCtxAssembler
from mas.runtime.driver.sync_bridge import SyncBridge
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.session import BacktrackCapReached, Session, SessionStatus

_logger = logging.getLogger("mas.runtime")
_RED = "\033[1;31m"
_RESET = "\033[0m"


class _ToolErrorAndListenerBridge(ExchangePlugin):
    """Second, independent ExchangePlugin subscriber alongside CliTraceExchangePlugin.

    Two behaviors that aren't display formatting, so they don't belong in
    CliTraceExchangePlugin (a generic, reusable trace renderer):
      - Always-on tool-call error surfacing: a tool_result whose text
        is a JSON error result is printed in RED to stderr and logged at ERROR
        level, regardless of --trace/--verbose, so a failing tool call (e.g.
        run_skill_script returning {"error": ...}) can never silently
        disappear from view.
      - Forwards every exchange record to an optional external listener (e.g.
        a chat-UI plugin) via SessionController.exchange_listener, if set.
    Subscribing this as its own plugin (rather than folding it into
    CliTraceExchangePlugin) keeps each subscriber single-purpose, and proves
    the additive subscribe_exchange() interface actually supports more than
    one concurrent consumer.
    """

    def __init__(self) -> None:
        self.agent_id = "n/a"
        self.exchange_listener: Any | None = None
        self.checkpoint_callback: Any | None = None

    def configure(
        self,
        *,
        agent_id: str,
        exchange_listener: Any | None,
        checkpoint_callback: Any | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.exchange_listener = exchange_listener
        self.checkpoint_callback = checkpoint_callback

    def on_exchange(self, record: ExchangeRecord) -> None:
        if callable(self.checkpoint_callback):
            try:
                self.checkpoint_callback(record)
            except Exception:
                _logger.exception("session checkpoint callback failed")
        if record.kind == "tool_result" and '"error"' in record.text:
            message = f"[{self.agent_id}] TOOL ERROR: {record.text.strip()}"
            print(f"{_RED}{message}{_RESET}", file=sys.stderr, flush=True)
            _logger.error(message)
        if callable(self.exchange_listener):
            try:
                self.exchange_listener(record)
            except Exception:
                _logger.exception("session exchange listener failed")


@dataclass
class ConversationConfig:
    single_turn: bool = False
    save_checkpoint_each_turn: bool = False
    checkpoint_label_prefix: str = "turn"


@dataclass
class TurnResult:
    trace: DriverTrace
    responses: list[EmitClientResponse] = field(default_factory=list)
    awaiting_hitl: bool = False

    @property
    def text(self) -> str:
        from mas.runtime.contracts.content_types import text_of

        parts = [text_of(r.content) for r in self.responses if text_of(r.content)]
        return "\n".join(parts).strip()

    @property
    def wake_after_s(self) -> float | None:
        """The wake-up the turn asked for at its end (the soonest), or None."""
        asked = [r.wake_after_s for r in self.responses if r.wake_after_s is not None]
        return min(asked) if asked else None


@dataclass
class SessionController:
    """Ctl control-plane session — same backend for CLI, curses, REST/WS adapters."""

    instance: RuntimeInstance
    display: ConversationDisplay
    hitl_terminal: Any | None = None
    checkpoint_store: Any | None = None
    managed_session: Session | None = field(default=None, repr=False)
    config: ConversationConfig = field(default_factory=ConversationConfig)
    verbose: int = 0
    trace: bool = False
    trace_timestamps: bool = False
    trace_engine: bool = False
    trace_summary: bool = False
    trace_color: bool = False
    agent_id: str = "n/a"
    llm_id: str = ""
    obs_recorder: Any | None = None
    exchange_listener: Any | None = None
    exchange_hub: Any | None = field(default=None, repr=False)
    # One id for the whole MAS run — every turn this controller ever runs
    # shares it (see _run_user_turn). Empty here means "mint a fresh one";
    # explicitly pass an existing value (e.g. from an entry agent's own
    # SessionController, threaded through make_workflow_send) to make a
    # delegated agent's calls part of that SAME session instead of starting
    # a new one — session_id is global to the MAS, unlike each turn's own
    # task_id, which stays local to whichever agent runs it.
    session_id: str = ""
    # When set, this controller is running a delegated turn. The specialist's
    # final EmitClientResponse is logged as AGENT->AGENT[caller], not AGENT->USER.
    caller_agent_id: str = ""
    # Overrides session_id as the WorkingMemoryRegistry key for this
    # controller's own agent (see _working_memory_key). Empty means use
    # session_id. Set by make_workflow_send when a delegate supplies context_id.
    working_memory_key: str = ""
    # The context id of this controller's turns: what a send from the turn carries on (empty: the default context).
    context_id: str = ""
    working_memory_registry: WorkingMemoryRegistry | None = field(default=None, repr=False)
    _turn: int = 0
    inflight: bool = field(default=False, repr=False)
    _turn_lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)
    _bridge: SyncBridge = field(default_factory=SyncBridge, repr=False, compare=False)
    # Held for every user turn when set: the lock a Flavour chain's requests to this agent take too
    # (``ChainHandles.turn_lock``), so a served agent never runs two turns at once.
    turn_guard: TurnGuard | None = field(default=None, repr=False, compare=False)
    # The inbox of this agent: a user input runs inside it, like a message does, so the agent is busy for the
    # inbox while it runs (a message for it waits and runs after it) and, with a ``turn_end``, its end is decided
    # (passed on, remembered, bounded) the same way.
    turn_end_inbox: Any | None = field(default=None, repr=False, compare=False)
    # How this agent gets the turn a turn end asks for (``ChainHandles.waker``); None: a wake-up is not honoured.
    wake: Callable[[float | None], None] | None = field(default=None, repr=False, compare=False)
    # The user address of the endpoint this controller serves (stdio, a socket, a protocol stack): ``user``, or
    # ``user:<id>`` for one of several users. What the request's agents say to the user is delivered there.
    ingress: str = "user"
    # The session's turns of other agents that wait for a human (``ChainHandles.held``): once this controller's own
    # turn waits for none, the operator answers theirs through it, and each ends in its own agent's inbox.
    held: dict[str, tuple[Any, Any, TurnResult]] = field(default_factory=dict, repr=False, compare=False)
    _trace_turn_start: float = 0.0
    _trace_plugin: CliTraceExchangePlugin | None = field(default=None, repr=False)
    _bridge_plugin: _ToolErrorAndListenerBridge | None = field(default=None, repr=False)
    _hub_plugin: Any | None = field(default=None, repr=False)
    _checkpoint_event_counter: int = field(default=0, repr=False)
    _queued_actor: str = field(default="", init=False, repr=False)
    _queued_source: str = field(default="", init=False, repr=False)

    @property
    def turn(self) -> int:
        return self._turn

    def restore_turn(self, n: int) -> None:
        """Set the completed-turn counter after checkpoint restore or backtrack."""
        if n < 0:
            raise ValueError("turn must be >= 0")
        self._turn = int(n)

    def __post_init__(self) -> None:
        if not self.session_id:
            self.session_id = str(uuid.uuid4())
        if self.wake is None:  # no inbox serves this agent: a pattern that needs one cannot run here
            from mas.ctl.manifest.spec_bindings import SpecBindingError
            from mas.ctl.session.receive_api import NO_INBOX, unmet_needs

            spec = getattr(getattr(getattr(self.instance, "kernel", None), "config", None), "agent_spec", None)
            problems = unmet_needs(spec, self.agent_id, None, why=f"{NO_INBOX}; run it with run-mas or the lab")
            if problems:
                raise SpecBindingError("; ".join(problems))

    def _working_memory_key(self) -> str:
        return self.working_memory_key or self.session_id

    def _trace_format_options(self) -> TraceFormatOptions:
        from mas.runtime.driver.driver import engine_model_id

        engine = getattr(self.instance, "driver", None)
        engine = getattr(engine, "engine", None) if engine is not None else None
        llm_name = engine_model_id(engine) or self.llm_id
        return TraceFormatOptions(
            timestamps=self.trace_timestamps,
            engine_io=self.trace_engine,
            summary_only=self.trace_summary,
            turn_start_mono=self._trace_turn_start,
            color=self.trace_color,
            agent_name=self.agent_id,
            llm_name=llm_name,
        )

    def _setup_exchange_tracing(self) -> None:
        """Configure the CLI trace + error/listener-bridge ExchangePlugins.

        Subscribes two persistent, single-purpose plugins to the driver's
        exchange_plugins list the first time this runs, then only updates
        their config on every subsequent turn — the driver's subscriber
        list is additive (see KernelDriver.subscribe_exchange), so
        re-running this every turn no longer risks discarding any other
        plugin (e.g. an external chat-UI plugin) registered on the same
        driver:
          - CliTraceExchangePlugin: normal exchange display (AGENT/LLM/TOOL
            lines), gated by --trace or --verbose as before.
          - _ToolErrorAndListenerBridge: tool-call *errors* are always
            surfaced — unconditionally printed in RED to stderr and logged
            at ERROR level, regardless of trace/verbose settings, so a
            failing tool call (e.g. run_skill_script returning
            {"error": ...}) can never silently disappear from view. Also
            forwards every exchange record to self.exchange_listener, if set.
        """
        if self._trace_plugin is None:
            self._trace_plugin = CliTraceExchangePlugin()
            self.instance.driver.subscribe_exchange(self._trace_plugin)
        if self._bridge_plugin is None:
            self._bridge_plugin = _ToolErrorAndListenerBridge()
            self.instance.driver.subscribe_exchange(self._bridge_plugin)
        if self._hub_plugin is None and self.exchange_hub is not None:
            from mas.runtime.boundary.obs.exchange_hub import HubExchangePlugin

            self._hub_plugin = HubExchangePlugin(self.exchange_hub, self.session_id)
            self.instance.driver.subscribe_exchange(self._hub_plugin)
        self._bridge_plugin.configure(
            agent_id=self.agent_id,
            exchange_listener=self.exchange_listener,
            checkpoint_callback=self._checkpoint_after_exchange,
        )

        # Skip normal display if neither trace nor verbose logging requested
        # (the error/listener bridge stays active regardless).
        if not self.trace and self.verbose < 1:
            self._trace_plugin.configure(
                trace=False, verbose=0, agent_id=self.agent_id, fmt=self._trace_format_options()
            )
            self.instance.driver.capture_engine_io = False
            return

        self._trace_turn_start = time.perf_counter()
        self.instance.driver.capture_engine_io = self.trace_engine
        self._trace_plugin.configure(
            trace=self.trace,
            verbose=self.verbose,
            agent_id=self.agent_id,
            fmt=self._trace_format_options(),
        )

    def _handle_list_skills(self) -> TurnResult:
        """Handle /skills command — list all available skills."""
        ctx = getattr(self.instance.driver, "ctx", None)
        registry = getattr(ctx, "skill_registry", None)
        if registry is None:
            self.display.on_system("Skills are not configured for this agent (no SkillCatalogPlugin attached).")
        elif not registry:
            self.display.on_system("No skills registered for this agent.")
        else:
            lines = ["Available skills:"]
            for rec in registry.all():
                activated = ""
                session_state = getattr(ctx, "skill_session_state", None)
                if session_state and session_state.is_activated(rec.name):
                    activated = " [activated]"
                lines.append(f"  /skill {rec.name}{activated} — {rec.description}")
            lines.append("Use /skill <name> to activate a skill.")
            self.display.on_system("\n".join(lines))
        return TurnResult(trace=None, responses=[])

    def _handle_activate_skill(self, name: str) -> TurnResult:
        """Handle /skill <name> command — user-explicit skill activation.

        Calls activate_skill() directly (harness-side), injects the body into
        ctx.injected_context so the model sees it on the next turn, and prints
        a confirmation.  This is the agentskills.io Step 4 user-explicit path:
        the harness handles lookup and injection without an LLM turn.
        """
        if not name:
            self.display.on_system("Usage: /skill <name>")
            return TurnResult(trace=None, responses=[])

        ctx = getattr(self.instance.driver, "ctx", None)

        try:
            from mas.library.skills.plugins.sk_tools import SkillToolsPlugin
        except ImportError:
            self.display.on_system("skills library not installed.")
            return TurnResult(trace=None, responses=[])

        plugin = SkillToolsPlugin()
        result = plugin.on_execute_tool("activate_skill", {"name": name}, ctx=ctx)

        if "error" in result:
            self.display.on_system(f"Skill error: {result['error']}")
        elif result.get("already_activated"):
            self.display.on_system(result.get("notice", f"Skill '{name}' already active."))
        else:
            content = result.get("content", "")
            if content and isinstance(ctx, AutoCtxAssembler):
                # Kept context: /reset preserves the skill and a checkpoint saves it.
                ctx.keep_context(content)
            elif content and ctx is not None:
                injected = getattr(ctx, "injected_context", None)
                if injected is not None:
                    injected.append(content)
                    # Re-capture baseline so /reset preserves the injected skill
                    capture = getattr(ctx, "capture_baseline", None)
                    if callable(capture):
                        capture()
            compat = result.get("compatibility")
            note = f" (compatibility: {compat})" if compat else ""
            self.display.on_system(f"Skill '{name}' activated{note}.")
        return TurnResult(trace=None, responses=[])

    def reset_session(self) -> bool:
        """Clear working memory and turn history; restore baseline system prompt."""
        try:
            self.instance.reset_session()
        except RuntimeError as exc:
            self.display.on_system(str(exc))
            return False
        # Drop this agent's registry snapshot too -- otherwise the *next*
        # turn's sync_working_memory_in() would restore the pre-reset
        # history right back, silently undoing the reset the user just asked
        # for (see docs/design/working-memory-compaction.md).
        (self.working_memory_registry or get_working_memory_registry()).drop(self._working_memory_key(), self.agent_id)
        self.restore_turn(0)
        self.display.on_system("session reset — working memory and turn history cleared; system prompt restored")
        return True

    async def _finalize_turn(self, result: TurnResult, *, trace: DriverTrace | None = None) -> None:
        """Commit completed turn to ctx (chat history + tool trajectory).

        Folds working memory into committed history whenever there's
        anything to fold — a final response, tool calls that already ran
        this turn, or both — even when the turn is still paused awaiting
        HITL. Whatever already executed this turn (e.g. a delegated
        sub-agent's tool calls before an approval gate) is real conversation
        content: it must not be silently dropped the moment the *next* turn
        starts and ``note_user_input()`` clears working memory (see
        ``docs/design/working-memory-compaction.md``). Checkpointing is
        unaffected — still only for a turn that actually completed.
        """
        response_text = result.text
        ctx = getattr(self.instance.driver, "ctx", None)
        note_resp = getattr(ctx, "note_agent_response", None)
        has_working_memory = bool(getattr(getattr(ctx, "working_memory", None), "messages", None))
        if callable(note_resp) and (response_text or has_working_memory):
            await settle(note_resp(response_text))
        sync_working_memory_out(
            self.instance,
            memory_key=self._working_memory_key(),
            agent_id=self.agent_id,
            registry=self.working_memory_registry,
        )
        if result.awaiting_hitl:
            return
        policy = self.managed_session.checkpoint_policy if self.managed_session is not None else None
        policy_checkpoint = bool(
            policy
            and (
                policy.mode == "every_turn"
                or (
                    policy.mode == "on_event"
                    and "every_n_turns" in policy.triggers
                    and policy.every_n_turns is not None
                    and self._turn % policy.every_n_turns == 0
                )
            )
        )
        if (self.config.save_checkpoint_each_turn or policy_checkpoint) and self.checkpoint_store is not None:
            label = f"{self.config.checkpoint_label_prefix}-{self._turn}"
            if self.managed_session is not None:
                self.managed_session.checkpoint(self.checkpoint_store, label=label)
            else:
                self.checkpoint_store.save(self.instance.record_checkpoint(label))

    def _checkpoint_after_exchange(self, record: ExchangeRecord) -> None:
        session = self.managed_session
        policy = session.checkpoint_policy if session is not None else None
        if policy is None or policy.mode != "on_event" or self.checkpoint_store is None:
            return
        trigger = (
            (record.kind == "llm_response" and "after_llm_call" in policy.triggers)
            or (record.kind == "tool_result" and "after_tool_call" in policy.triggers)
            or (record.kind == "tool_call" and record.destructive and "before_destructive_tool" in policy.triggers)
        )
        if trigger:
            self._checkpoint_event_counter += 1
            session.checkpoint(
                self.checkpoint_store,
                label=f"event-{self._turn:04d}-{self._checkpoint_event_counter:04d}",
            )

    def run_turn(
        self,
        text: str,
        *,
        turn_id: str | None = None,
        auto_hitl: bool = True,
        parent_call_id: str = "",
        upstream_correlation_id: int | None = None,
        dequeued: bool = False,
        content: Any = None,
        sender: str = "",
        intent: str = "",
        message_id: str = "",
        timeout_s: float | None = None,
    ) -> TurnResult:
        """Sync entry for callers that are not async: :meth:`arun_turn` on this controller's own loop.

        ``dequeued`` says ``text`` was already taken off the session's turn queue by
        the caller (the A2A mailbox), so it is not queued again. With ``timeout_s`` the turn is cancelled when
        the time is up and ``TimeoutError`` is raised.
        """
        turn = self.arun_turn(
            text,
            turn_id=turn_id,
            auto_hitl=auto_hitl,
            parent_call_id=parent_call_id,
            upstream_correlation_id=upstream_correlation_id,
            dequeued=dequeued,
            content=content,
            sender=sender,
            intent=intent,
            message_id=message_id,
        )
        return self._bridge.run(turn if timeout_s is None else asyncio.wait_for(turn, max(0.0, timeout_s)))

    def _reject_if_paused(self) -> None:
        session = self.managed_session
        if session is not None and session.status is SessionStatus.PAUSED:
            raise SessionPaused(session.session_id, reason=session.pause_reason)

    def _take_queued_or_direct(self, text: str) -> str:
        queue = getattr(self, "turn_queue", None)
        session_id = getattr(self, "session_id", "") or ""
        if queue is None or not session_id:
            return text
        if text:
            queue.enqueue(session_id, text, source="run_turn")
        item = queue.pop(session_id)
        if item is None:
            self._queued_actor = ""
            self._queued_source = ""
            return text
        self._queued_actor = item.actor
        self._queued_source = item.source
        return item.text

    async def _handle_steer(self, text: str, *, turn_id: str | None, auto_hitl: bool) -> TurnResult:
        from mas.runtime.schema.ingress import OperatorSteerReceived

        steer_text = text.strip()[7:].strip()
        self._turn += 1
        tid = turn_id or f"steer{self._turn}"
        on_system = getattr(self.display, "on_system", None)
        if callable(on_system):
            on_system(f"operator steer: {steer_text}")
        self._setup_exchange_tracing()
        sync_working_memory_in(
            self.instance,
            memory_key=self._working_memory_key(),
            agent_id=self.agent_id,
            registry=self.working_memory_registry,
        )
        # New exclusive cycle when idle. While generating, ControlContract.steer
        # preempts streamed tokens into this same session instead of calling here.
        sender = self._queued_actor
        source = self._queued_source
        trace = await self.instance.afeed(
            OperatorSteerReceived(
                steer_id=tid,
                context_text=steer_text,
                source=source,
                sender=sender,
                intent="steer" if sender or source == "peer" else "",
            )
        )
        if auto_hitl:
            trace = await self._adrain_hitl(trace)
        self._present_trace(trace)
        return TurnResult(trace=trace, responses=list(trace.client_responses))

    async def arun_turn(
        self,
        text: str,
        *,
        turn_id: str | None = None,
        auto_hitl: bool = True,
        parent_call_id: str = "",
        upstream_correlation_id: int | None = None,
        dequeued: bool = False,
        content: Any = None,
        sender: str = "",
        intent: str = "",
        message_id: str = "",
    ) -> TurnResult:
        """Run one user turn. One session runs one turn at a time: a second one raises ``SessionBusy``.

        ``dequeued`` says ``text`` was already taken off the session's turn queue by the caller (the A2A
        mailbox), so it is not queued again. ``turn_guard`` is held for the whole turn, so a request that
        comes in over a chain waits for it.
        """
        guard = self.turn_guard.ahold() if self.turn_guard is not None else nullcontext()
        async with guard:
            with bound_session(self.session_id or ""), bound_context(self.context_id):
                turn = partial(
                    self._arun_turn_guarded,
                    turn_id=turn_id,
                    auto_hitl=auto_hitl,
                    parent_call_id=parent_call_id,
                    upstream_correlation_id=upstream_correlation_id,
                    dequeued=dequeued,
                    content=content,
                    sender=sender,
                    intent=intent,
                    message_id=message_id,
                )
                inbox = self.turn_end_inbox
                if inbox is None or sender or dequeued:
                    result = await turn(text)
                else:
                    result = await self._arun_in_inbox(inbox, turn, text, turn_id)
                if self.wake is not None and not result.awaiting_hitl:
                    self.wake(result.wake_after_s)  # each turn end says it again: none asked cancels the last
                return self._or_held(result)

    def _or_held(self, result: TurnResult) -> TurnResult:
        """``result``, or, when it waits for no human, the first held turn of another agent: its request is the one the
        operator answers next (:meth:`asubmit_hitl`)."""
        if not self.held or result.awaiting_hitl:
            return result
        _, _, paused = next(iter(self.held.values()))
        return TurnResult(trace=paused.trace, responses=result.responses, awaiting_hitl=True)

    async def _arun_in_inbox(self, inbox: Any, turn: Any, text: str, turn_id: str | None) -> TurnResult:
        """Run a user input as a turn of the agent's inbox: the inbox counts it and decides how it ends. Its trace
        id comes from the session, the agent and the turn, so a replay of the same user turn sends nothing twice."""
        results: list[TurnResult] = []

        async def run(prompt: str) -> str:
            results.append(await turn(prompt))
            return self._inbox_text(results[-1])

        key = f"{self.session_id}\t{self.agent_id}\t{turn_id or self._turn + 1}"
        trace = hashlib.sha256(key.encode()).hexdigest()[:32]
        loop = asyncio.get_running_loop()
        return await self._through_inbox(
            results, inbox.run_request, self.agent_id, self.session_id or "", text, run, loop, self.ingress, trace
        )

    def _inbox_text(self, result: TurnResult) -> str:
        """The text of a turn for the inbox: a ``Paused`` text while it waits for a human; a failed turn raises, so
        the inbox takes its error path."""
        from mas.ctl.ui.turn_result import turn_failed, turn_failure_message
        from mas.library.standard.lib.comm.receive_host import Paused

        if result.awaiting_hitl:
            return Paused(result.text)
        if turn_failed(result):
            raise RuntimeError(turn_failure_message(result, self.agent_id))
        return result.text

    async def _through_inbox(self, results: list[TurnResult], call: Any, *args: Any) -> TurnResult:
        """``call(*args)`` on a thread (the inbox code is synchronous; the turn finishes on this loop), and the
        turn's result: a failure that went up is the failed turn, as without the inbox; with no turn run (a request
        past its bound), the text the inbox returned."""
        from mas.ctl.ui.turn_result import turn_failed
        from mas.runtime.schema.egress import EmitClientResponse

        try:
            out = await asyncio.to_thread(call, *args)
        except Exception:
            if results and turn_failed(results[-1]):
                return results[-1]
            raise
        if results:
            return results[-1]
        return TurnResult(trace=None, responses=[EmitClientResponse(content=str(out), finish_reason="error")])

    async def _arun_turn_guarded(
        self,
        text: str,
        *,
        turn_id: str | None = None,
        auto_hitl: bool = True,
        parent_call_id: str = "",
        upstream_correlation_id: int | None = None,
        dequeued: bool = False,
        content: Any = None,
        sender: str = "",
        intent: str = "",
        message_id: str = "",
    ) -> TurnResult:
        if text.strip().lower() == "/backtrack" or text.strip().lower().startswith("/backtrack "):
            return self._handle_backtrack(text)
        inject_now = text.strip().lower().startswith("/steer ")
        with self._turn_lock:
            if self.inflight:
                raise SessionBusy(self.session_id or "session", method="run_turn")
            self.inflight = True
        try:
            if inject_now:
                return await self._handle_steer(text, turn_id=turn_id, auto_hitl=auto_hitl)

            stripped = text.strip()
            if stripped.lower() == "/skills":
                return self._handle_list_skills()
            if stripped.lower() == "/skill" or stripped.lower().startswith("/skill "):
                skill_name = stripped[len("/skill") :].strip()
                return self._handle_activate_skill(skill_name)

            self._reject_if_paused()
            if dequeued:
                self._queued_actor = ""
                self._queued_source = ""
            else:
                text = self._take_queued_or_direct(text)
            if text.strip().lower().startswith("/steer "):
                return await self._handle_steer(text, turn_id=turn_id, auto_hitl=auto_hitl)
            return await self._arun_user_turn(
                text,
                turn_id=turn_id,
                auto_hitl=auto_hitl,
                parent_call_id=parent_call_id,
                upstream_correlation_id=upstream_correlation_id,
                content=content,
                sender=sender,
                intent=intent,
                message_id=message_id,
            )
        finally:
            with self._turn_lock:
                self.inflight = False

    def _handle_backtrack(self, text: str) -> TurnResult:
        """Restore retained session state and optionally inject a steering note."""
        if self.managed_session is None or self.checkpoint_store is None:
            self.display.on_system("backtrack unavailable: no managed checkpoint session")
            return TurnResult(trace=None, responses=[])
        parts = text.strip().split(maxsplit=2)
        steps = 1
        steering_text = ""
        if len(parts) > 1:
            try:
                steps = int(parts[1])
                steering_text = parts[2] if len(parts) > 2 else ""
            except ValueError:
                steering_text = " ".join(parts[1:])
        try:
            path = self.managed_session.backtrack(
                self.checkpoint_store,
                steps=steps,
                steering_text=steering_text,
            )
        except (OSError, ValueError) as exc:
            self.display.on_system(f"backtrack failed: {exc}")
            return TurnResult(trace=None, responses=[])
        self.display.on_system(f"backtracked to checkpoint: {path}")
        return TurnResult(trace=None, responses=[])

    async def _arun_user_turn(
        self,
        text: str,
        *,
        turn_id: str | None = None,
        auto_hitl: bool = True,
        parent_call_id: str = "",
        upstream_correlation_id: int | None = None,
        content: Any = None,
        sender: str = "",
        intent: str = "",
        message_id: str = "",
    ) -> TurnResult:
        from mas.ctl.manifest.mas_agent_merge import reset_engine_delegation

        reset_engine_delegation(getattr(self.instance.driver, "engine", None))
        sync_working_memory_in(
            self.instance,
            memory_key=self._working_memory_key(),
            agent_id=self.agent_id,
            registry=self.working_memory_registry,
        )
        self._turn += 1
        tid = turn_id or f"u{self._turn}"
        if hasattr(self.instance, "driver") and hasattr(self.instance.driver, "caller_agent_id"):
            self.instance.driver.caller_agent_id = self.caller_agent_id
        if self.display is not None:
            from mas.runtime.contracts.content_types import text_of

            shown = text if content is None else (text_of(content, media="placeholder") or text)
            self.display.on_user(shown, turn_id=tid)
        on_working = getattr(self.display, "on_working", None)
        if callable(on_working):
            on_working()
        self._setup_exchange_tracing()
        queued_source = self._queued_source
        queued_actor = self._queued_actor
        trace = await self.instance.arun_user_text(
            text,
            turn_id=tid,
            parent_call_id=parent_call_id,
            session_id=self.session_id,
            upstream_correlation_id=upstream_correlation_id,
            source=queued_source,
            sender=sender or queued_actor,
            intent=intent or ("steer" if queued_source == "peer" else ""),
            message_id=message_id,
            content=content,
        )
        end_working = getattr(self.display, "end_working", None)
        if callable(end_working):
            end_working()
        while True:
            if auto_hitl:
                trace = await self._adrain_hitl(trace)
            if not auto_hitl:
                break
            if not self._session_awaiting_operator():
                break
            if self.hitl_terminal is None or not trace.hitl_requests:
                break
        self._present_trace(trace)
        result = TurnResult(
            trace=trace,
            responses=list(trace.client_responses),
            awaiting_hitl=trace.awaiting_hitl,
        )
        if await self._handle_automatic_backtrack(trace):
            return result
        await self._finalize_turn(result, trace=trace)
        return result

    async def _handle_automatic_backtrack(self, trace: DriverTrace) -> bool:
        """Restore on the explicit kernel signal; patterns never own rollback."""
        session = self.managed_session
        if session is None or self.checkpoint_store is None:
            return False
        error = next(
            (item for item in trace.boundary_errors if getattr(item, "code", "") == "INGRESS_BACKTRACK"),
            None,
        )
        if error is None:
            return False
        error_text = getattr(error, "message", "")
        steering_text = f"A previous attempt failed with: {error_text}. Avoid repeating that approach."
        try:
            session.backtrack(
                self.checkpoint_store,
                steps=session.backtrack_policy.get("steps", 1),
                steering_text=steering_text,
                automatic=True,
            )
        except BacktrackCapReached as exc:
            if exc.action == "stop_backtracking":
                return False
            if exc.action == "terminate":
                await self.instance.aabort(reason=str(exc))
                session.status = SessionStatus.TERMINATED
            else:
                await self.instance.apause(reason=str(exc))
                session.status = SessionStatus.PAUSED
            self.display.on_system(str(exc))
        except (OSError, ValueError) as exc:
            self.display.on_system(f"automatic backtrack failed: {exc}")
        return True

    def submit_hitl(self, resolve, *, auto_hitl: bool = True) -> TurnResult:
        """Sync entry for callers that are not async: :meth:`asubmit_hitl` on this controller's own loop."""
        return self._bridge.run(self.asubmit_hitl(resolve, auto_hitl=auto_hitl))

    async def asubmit_hitl(self, resolve, *, auto_hitl: bool = True) -> TurnResult:
        """Feed HITL_RESOLVE after UI collects operator choice, to the agent whose turn asked for it: this one, or a
        held turn of another agent (:attr:`held`)."""
        for agent, (peer, inbox, paused) in list(self.held.items()):
            if any(request.request_id == resolve.request_id for request in paused.trace.hitl_requests):
                result = await peer._aresume(inbox, resolve, auto_hitl)
                if result.awaiting_hitl:
                    self.held[agent] = (peer, inbox, result)
                else:
                    del self.held[agent]
                return self._or_held(result)
        return self._or_held(await self._aresume(self.turn_end_inbox, resolve, auto_hitl))

    async def _aresume(self, inbox: Any, resolve: Any, auto_hitl: bool) -> TurnResult:
        """Carry the turn that waits for a human on. A turn the agent's inbox runs carries on there, so the inbox ends
        it once it is over."""
        if inbox is None or not inbox.has_turn_end(self.agent_id):
            return await self._asubmit_hitl(resolve, auto_hitl=auto_hitl)
        results: list[TurnResult] = []

        async def run() -> str:
            results.append(await self._asubmit_hitl(resolve, auto_hitl=auto_hitl))
            return self._inbox_text(results[-1])

        loop = asyncio.get_running_loop()
        return await self._through_inbox(results, inbox.resume_paused, self.agent_id, self.session_id or "", run, loop)

    async def _asubmit_hitl(self, resolve, *, auto_hitl: bool = True) -> TurnResult:
        self._setup_exchange_tracing()
        trace = await self.instance.afeed(resolve)
        if auto_hitl:
            trace = await self._adrain_hitl(trace)
        self._present_trace(trace)
        result = TurnResult(
            trace=trace,
            responses=list(trace.client_responses),
            awaiting_hitl=trace.awaiting_hitl,
        )
        await self._finalize_turn(result, trace=trace)
        return result

    async def _adrain_hitl(self, trace: DriverTrace) -> DriverTrace:
        """Async :meth:`_drain_hitl`: the operator prompt may block, so it runs in a worker thread."""
        while trace.awaiting_hitl and self.hitl_terminal is not None:
            if not trace.hitl_requests:
                break
            request = trace.hitl_requests[-1]
            self.display.on_hitl_request(request)
            resolve = await asyncio.to_thread(self.hitl_terminal.resolve, request)
            trace = await self.instance.afeed(resolve)
        return trace

    def _present_trace(self, trace: DriverTrace) -> None:
        if self.display is None:  # a lab or inbox-started turn: nobody to show it to
            return
        # HITL already drained in _drain_hitl; do not re-print pending requests.
        if not self.trace:
            for resp in trace.client_responses:
                self._present_client_response(resp)
        for err in trace.boundary_errors:
            self._present_boundary_error(err)

    def _present_client_response(self, resp: EmitClientResponse) -> None:
        from mas.runtime.contracts.content_types import text_of

        body = text_of(resp.content)
        if resp.finish_reason == "error":
            self.display.on_turn_error(body)
        elif body.strip():
            self.display.on_agent(body)

    def _present_boundary_error(self, err: object) -> None:
        code = getattr(err, "code", str(err))
        message = getattr(err, "message", "") or ""
        if message.strip():
            self.display.on_turn_error(message.strip(), detail=str(code))
        else:
            self.display.on_turn_error(str(code))

    def _session_awaiting_operator(self) -> bool:
        from mas.runtime.machines.gov import gov_is_hitl_pending

        return gov_is_hitl_pending(self.instance.kernel.q)


def close_observability(controller: SessionController, status: str = "success", error: str = "") -> None:
    from mas.runtime.layers.lifecycle import call_stop

    call_stop(controller.instance)
    controller._bridge.close()
    if controller.obs_recorder is not None:
        controller.obs_recorder.close(status, error)
    elif hasattr(controller.instance, "obs_plugin_set") and controller.instance.obs_plugin_set:
        controller.instance.obs_plugin_set.close(status, error)


def run_session_loop(
    controller: SessionController,
    *,
    interactive: bool,
    scripted: list[str],
) -> int:
    """Single entry for ctl stdout executors. Returns process exit code (0 = ok)."""
    from mas.ctl.ui.turn_result import turn_failed

    if interactive:
        from mas.ctl.session.operator_console import OperatorConsole

        OperatorConsole().run(
            controller,
            initial=scripted[0] if scripted else None,
        )
        return 0
    exit_code = 0
    for text in scripted:
        if turn_failed(controller.run_turn(text)):
            exit_code = 1
    return exit_code
