#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Run the lifecycle hooks of a run: the rows of the infra, in order on open and in reverse order on close.

One :class:`LifecycleSession` per run. Each call to a hook is bounded by a timeout. A close runs for every hook whose
open was attempted. The same event for the same scope runs once. A hook that raises is reported by its type only.

A hook is *blocking* (the default) or not. A blocking hook is waited for: the listener does not open, the run does
not start, before it returns, and ``on_error: fail`` can stop them. A non-blocking hook is queued on its own worker and
the caller goes on at once; its events still run one after another, in order, and a failure is only logged. The queue
is drained, with a bound, when the process exits. The plugin says which it is (``blocking``); a row can override it.
"""

from __future__ import annotations

import atexit
import contextvars
import dataclasses
import fnmatch
import logging
import os
import queue
import signal
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.hooks import (
    AGENT_ATTRIBUTES,
    AGENT_CLOSED,
    AGENT_FAILED,
    AGENT_OPENED,
    CARD_PREFIX,
    CLOSES,
    FAILURES,
    LIFECYCLE_HOOK_TYPE,
    OPENINGS,
    RUN_ATTRIBUTES,
    RUN_ENDED,
    RUN_FAILED,
    RUN_STARTED,
    Binding,
    HookContext,
    HookError,
    LifecycleHook,
    RunBinding,
)
from mas.runtime.aio import new_thread
from mas.runtime.secrets import SecretRef, child_env, current_resolver

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 30.0
MAX_TIMEOUT_S = 300.0
ON_ERROR = ("log", "fail")
DRAIN_S = 30.0  # how long the process waits at exit for the calls still queued on non-blocking hooks

_EXIT_SIGNALS = tuple(s for s in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)) if s is not None)
_sessions: weakref.WeakSet[LifecycleSession] = weakref.WeakSet()
_armed = False
_previous_handlers: dict[int, Any] = {}


def _on_signal(signum: int, frame: Any) -> None:
    """A TERM or HUP ends the process: close what is open, drain the queues, then do what the signal would have."""
    for session in list(_sessions):
        try:
            session.close_open()
            session.drain()
        except Exception:
            logger.debug("closing lifecycle hooks on a signal failed", exc_info=True)
    previous = _previous_handlers.get(signum, signal.SIG_DFL)
    if callable(previous):
        previous(signum, frame)
        return
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _arm(session: LifecycleSession) -> None:
    """Once per process, the first time a hook is called: TERM and HUP close the open hooks before the process ends
    (KILL and a power cut cannot be caught)."""
    global _armed
    _sessions.add(session)
    if _armed or threading.current_thread() is not threading.main_thread():
        return  # a handler can only be set from the main thread; a normal exit is covered by atexit
    _armed = True
    for signum in _EXIT_SIGNALS:
        try:
            _previous_handlers[signum] = signal.signal(signum, _on_signal)
        except (ValueError, OSError):
            _previous_handlers.pop(signum, None)


def hook_class(name: str) -> type | None:
    """The class registered under ``type: lifecycle_hook`` for ``name``, or None."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    registry.register_type(LIFECYCLE_HOOK_TYPE)
    info = registry.resolve_by_type(LIFECYCLE_HOOK_TYPE, name)
    return info.load_class() if info is not None else None


def installed_hooks() -> list[str]:
    from mas.runtime.registry import get_registry

    return sorted(e.shortcuts[0] for e in get_registry().entries_of_type(LIFECYCLE_HOOK_TYPE) if e.shortcuts)


def row_events(row: Mapping[str, Any], cls: type) -> frozenset[str]:
    """The events a row asks for: its own ``events`` filter, else everything the plugin supports."""
    supported = frozenset(getattr(cls, "events", ()))
    asked = row.get("events")
    return supported & frozenset(asked) if asked else supported


def attribute(run: RunBinding, binding: Binding | None, key: str) -> str | None:
    """The value of one attribute of an event as text, or None when the event does not carry it.

    ``run.<name>`` is the run's; ``card.<path>`` is a path into the agent card (``card.capabilities.streaming``); the
    others are the agent's (``agent_id``, ``a2a_url``, ``mcp_url``, ``address``, ``did``). A flag is ``true`` or
    ``false``; a list or a mapping is not an attribute.
    """
    if key in RUN_ATTRIBUTES:
        value: Any = getattr(run, key.removeprefix("run."), None)
    elif binding is None:
        return None
    elif key in AGENT_ATTRIBUTES:
        value = getattr(binding, key, None)
    elif key.startswith(CARD_PREFIX):
        value = binding.card
        for part in key.removeprefix(CARD_PREFIX).split("."):
            value = value.get(part) if isinstance(value, Mapping) else None
    else:
        return None
    if value is None or isinstance(value, (Mapping, list, tuple)):
        return None
    return str(value).lower() if isinstance(value, bool) else str(value)


def selects(row: Mapping[str, Any], run: RunBinding, binding: Binding | None) -> bool:
    """Does the row's ``where`` take this event? Every key must match (and), any pattern of a key will do (or).

    A pattern is a glob (``*``, ``?``). An attribute the event does not carry, or that is empty, matches nothing.
    No ``where`` takes every event.
    """
    for key, patterns in (row.get("where") or {}).items():
        value = attribute(run, binding, key)
        if not value:
            return False
        wanted = [patterns] if isinstance(patterns, str) else patterns
        if not any(fnmatch.fnmatchcase(value, str(pattern)) for pattern in wanted):
            return False
    return True


def is_blocking(row: Mapping[str, Any], cls: type) -> bool:
    """Is the caller made to wait for this row's hook? The row's ``blocking``, else the plugin's, else yes."""
    asked = row.get("blocking")
    return bool(getattr(cls, "blocking", True) if asked is None else asked)


class _MaskingLogger(logging.LoggerAdapter):
    """The logger a hook gets: a revealed secret is masked and no traceback is printed."""

    def __init__(self, logger: logging.Logger, revealed: set[str]) -> None:
        super().__init__(logger, {})
        self._revealed = revealed

    def log(self, level: int, msg: Any, *args: Any, **kwargs: Any) -> None:
        if not self.isEnabledFor(level):
            return
        try:
            text = str(msg) % args if args else str(msg)
        except (TypeError, ValueError):
            text = str(msg)
        for value in self._revealed:
            if value:
                text = text.replace(value, "***")
        kwargs.pop("exc_info", None)
        kwargs.pop("stack_info", None)
        self.logger.log(level, "%s", text, **kwargs)


@dataclasses.dataclass(frozen=True)
class _Asked:
    """A blocking hook that was called on an event: what a later ``commit`` or ``abort`` needs."""

    hook: LifecycleHook
    ctx: HookContext
    timeout: float
    hook_id: str


class LifecycleSession:
    """The active hook rows of one run and what each has been told.

    ``rows`` are ``{id, plugin, params, events, on_error, enabled, timeout_s}`` in call order (secret params are
    ``SecretRef``). ``reveal`` reads a secret (default: the process resolver); every value it returns is masked in
    what a hook logs. ``host_env`` is what a child process of a hook may inherit (default: mas-ctl's child env).
    """

    def __init__(
        self,
        rows: Iterable[Mapping[str, Any]],
        infra: ResolvedInfra,
        run: RunBinding,
        *,
        reveal: Callable[[SecretRef], str] | None = None,
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        self.rows = [dict(row) for row in rows]
        self.infra = infra
        self._run = run
        self._bindings: dict[str, Binding] = {b.agent_id: b for b in run.agents}
        self._reveal = reveal
        self.host_env = dict(child_env() if host_env is None else host_env)
        self._revealed: set[str] = set()
        self._log = _MaskingLogger(logger, self._revealed)
        self._hooks: dict[str, LifecycleHook] = {}
        self._attempted: dict[tuple[str, str], list[dict[str, Any]]] = {}  # (opening event, scope) -> rows tried
        self._done: set[tuple[str, str]] = set()
        self._pending: dict[tuple[str, str], list[_Asked]] = {}  # (opening event, scope) -> asked, not yet settled
        self._lock = threading.RLock()
        self._queues: dict[str, queue.SimpleQueue[tuple[Any, ...] | None]] = {}
        self._workers: dict[str, threading.Thread] = {}

    # -- what the entry points call -------------------------------------------------------------------------------

    @property
    def run(self) -> RunBinding:
        return dataclasses.replace(self._run, agents=tuple(self._bindings.values()))

    def opened(self, agent_id: str, *, url: str | None = None, card: Mapping[str, Any] | None = None) -> None:
        """``agent.opened``: ``agent_id`` is served at ``url`` (its A2A Application row when omitted)."""
        base = self._bindings.get(agent_id) or Binding(
            agent_id=agent_id, name=self._run.name, version=self._run.version, description=self._run.description
        )
        binding = dataclasses.replace(base, a2a_url=url or base.a2a_url, card=dict(card) if card else base.card)
        self._bindings[agent_id] = binding
        self._fire(AGENT_OPENED, binding)

    def closed(self, agent_id: str) -> None:
        """``agent.closed``: for the hooks whose ``agent.opened`` ran for ``agent_id``, last first."""
        binding = self._bindings.get(agent_id)
        if binding is not None:
            self._fire(AGENT_CLOSED, binding)

    def run_started(self) -> None:
        self._fire(RUN_STARTED, None)

    def run_ended(self) -> None:
        self._fire(RUN_ENDED, None)

    def agent_failed(self, agent_id: str) -> None:
        """``agent.failed``: ``agent_id`` could not be served, or stopped being served with an error."""
        binding = self._bindings.get(agent_id)
        if binding is None:
            binding = Binding(
                agent_id=agent_id, name=self._run.name, version=self._run.version, description=self._run.description
            )
        self._fire(AGENT_FAILED, binding)

    def run_failed(self) -> None:
        """``run.failed``: the run ended with an error (told before ``run.ended``)."""
        self._fire(RUN_FAILED, None)

    def close_open(self) -> None:
        """Send the closing event for every opening one that ran and was not closed (a signal, an early exit)."""
        closing_of = {opening: closing for closing, opening in CLOSES.items()}
        with self._lock:
            pending = [(closing_of[opening], scope) for opening, scope in self._attempted if opening in closing_of]
        for event, scope in reversed(pending):
            self._fire(event, self._bindings.get(scope) if scope else None)

    # -- internals -------------------------------------------------------------------------------------------------

    def _reveal_and_remember(self, ref: SecretRef) -> str:
        value = self._reveal(ref) if self._reveal is not None else current_resolver().reveal(ref)
        self._revealed.add(value)
        return value

    def _hook(self, row: Mapping[str, Any]) -> tuple[LifecycleHook | None, type | None]:
        name = str(row.get("plugin") or "")
        cls = hook_class(name)
        if cls is None:
            return None, None
        if row["id"] not in self._hooks:
            self._hooks[row["id"]] = cls()
        return self._hooks[row["id"]], cls

    def _fire(self, event: str, binding: Binding | None) -> None:
        scope = binding.agent_id if binding is not None else ""
        closing = event in CLOSES
        if closing or event in FAILURES:
            self.abort_opened(scope)  # still asked and never committed: it did not open
        _arm(self)
        with self._lock:
            if (event, scope) in self._done:
                return  # the same event for the same scope runs once
            self._done.add((event, scope))
            key = (CLOSES.get(event, event), scope)
            if closing:
                rows = list(reversed(self._attempted.pop(key, [])))
            else:
                rows = [row for row in self.rows if row.get("enabled", True)]
        if not closing:
            rows = [row for row in rows if selects(row, self.run, binding)]
        prepared: list[_Asked] = []  # the blocking hooks of an opening event that passed
        try:
            for row in rows:
                self._call(row, event, binding, closing=closing, key=key, prepared=prepared)
        except HookError:
            self._settle("abort", event, prepared)
            raise
        if prepared:
            with self._lock:
                self._pending[key] = prepared

    def commit_opened(self, agent_id: str = "") -> None:
        """The agent (or, with no ``agent_id``, the run) is really open: ``commit`` the hooks that were asked."""
        self._settle_pending("commit", agent_id)

    def abort_opened(self, agent_id: str = "") -> None:
        """It did not open: ``abort`` the hooks that were asked. A close or a failure event does this by itself."""
        self._settle_pending("abort", agent_id)

    def _settle_pending(self, method: str, scope: str) -> None:
        event = AGENT_OPENED if scope else RUN_STARTED
        with self._lock:
            asked = self._pending.pop((event, scope), [])
        self._settle(method, event, asked)

    def _call(
        self,
        row: dict[str, Any],
        event: str,
        binding: Binding | None,
        *,
        closing: bool,
        key: Any,
        prepared: list[_Asked],
    ) -> None:
        hook_id, policy = str(row["id"]), row.get("on_error", "log")
        try:
            hook, cls = self._hook(row)
            if hook is None or cls is None:
                raise HookError(f"lifecycle hook {hook_id!r}: plugin {row.get('plugin')!r} is not installed")
            if event not in row_events(row, cls):
                return
            if not closing:
                with self._lock:
                    self._attempted.setdefault(key, []).append(row)
            ctx = HookContext(
                event=event,
                hook_id=hook_id,
                params=row.get("params") or {},
                run=self.run,
                binding=binding,
                infra=self.infra,
                reveal=self._reveal_and_remember,
                host_env=self.host_env,
                log=self._log,
                blocking=is_blocking(row, cls),
            )
            timeout = min(float(row.get("timeout_s") or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S)
            if ctx.blocking:
                asked = _Asked(hook, ctx, timeout, hook_id)
                try:
                    self._bounded(hook, event, ctx, hook_id, timeout)
                except HookError:
                    self._settle("abort", event, [asked])
                    raise
                if event in OPENINGS:
                    prepared.append(asked)
            else:
                self._enqueue(hook_id, (hook, event, ctx, timeout))
        except HookError as exc:
            if policy == "fail" and not closing and event not in FAILURES:
                raise
            self._log.warning("%s; continuing", exc)

    def _settle(self, method: str, event: str, asked: list[_Asked]) -> None:
        """Tell the hooks that were asked on an opening event that it went ahead (``commit``) or did not (``abort``).

        Only a hook that has the method is called. A failure is logged: the remote end drops what it holds at its
        deadline.
        """
        for item in asked if event in OPENINGS else ():
            if callable(getattr(item.hook, method, None)):
                try:
                    self._bounded(item.hook, event, item.ctx, item.hook_id, item.timeout, method)
                except HookError as exc:
                    self._log.warning("%s; continuing", exc)

    def _enqueue(self, hook_id: str, item: tuple[Any, ...]) -> None:
        """Hand a call to the hook's own worker; the calls of one hook run one after another, in order."""
        with self._lock:
            if hook_id not in self._queues:
                self._queues[hook_id] = queue.SimpleQueue()
                context = contextvars.copy_context()  # the worker sees the caller's secret resolver
                worker = new_thread(lambda: context.run(self._work, hook_id), daemon=True)
                self._workers[hook_id] = worker
                worker.start()
                if len(self._workers) == 1:
                    atexit.register(self.drain)
            self._queues[hook_id].put(item)

    def _work(self, hook_id: str) -> None:
        inbox = self._queues[hook_id]
        while (item := inbox.get()) is not None:
            hook, event, ctx, timeout = item
            try:
                self._bounded(hook, event, ctx, hook_id, timeout)
            except HookError as exc:
                self._log.warning("%s; continuing", exc)

    def drain(self, timeout_s: float = DRAIN_S) -> None:
        """Wait, up to ``timeout_s`` in all, for the calls queued on non-blocking hooks. Called at process exit."""
        with self._lock:
            workers = dict(self._workers)
            for hook_id in workers:
                self._queues[hook_id].put(None)
        deadline = time.monotonic() + timeout_s
        for hook_id, worker in workers.items():
            worker.join(max(0.0, deadline - time.monotonic()))
            if worker.is_alive():
                self._log.warning("lifecycle hook %r still had calls queued at exit; abandoned", hook_id)

    def _bounded(
        self, hook: LifecycleHook, event: str, ctx: HookContext, hook_id: str, timeout: float, method: str = "on"
    ) -> None:
        failure: list[str] = []

        def target() -> None:
            try:
                getattr(hook, method)(event, ctx)
            except Exception as exc:  # the text of a hook's error may hold a secret: keep its type only
                failure.append(type(exc).__name__)

        context = contextvars.copy_context()  # the hook sees the caller's secret resolver
        thread = new_thread(lambda: context.run(target), daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise HookError(f"lifecycle hook {hook_id!r} timed out on {event} after {timeout:g}s")
        if failure:
            raise HookError(f"lifecycle hook {hook_id!r} failed on {event} ({failure[0]})")
