#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""NativeObservabilityPlugin — read-mode export: TransitionEvent → events.jsonl + EventStream."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from mas.library.standard.lib.observability.emit import (
    EventEmitter,
    FanOutEmitter,
    JsonlFileEmitter,
    StdoutJsonlEmitter,
)
from mas.library.standard.lib.observability.native.emit_transition import project_transition
from mas.library.standard.lib.observability.native.transform import NativeObservabilityTransform, TransformContext
from mas.library.standard.lib.observability.plain import plain_data
from mas.runtime.boundary.obs.binding import ObservabilityBinding
from mas.runtime.boundary.obs.event_stream import publish_event
from mas.runtime.boundary.obs.observability_plugin import ObservabilityPlugin
from mas.runtime.boundary.obs.transition import TransitionEvent
from mas.runtime.schema.transport import TransportEvent
from mas.runtime.trace_io import DEFAULT_LEVEL
from mas.runtime.transport.config import NATIVE_SINK_NAMES, plugin_cfg
from mas.runtime.transport.emit import bind_sink, unbind_sink

_logger = logging.getLogger(__name__)


_plain = plain_data  # the shared helper, under the name this module has always used


def _parse_categories(raw: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if raw is None:
        return (), ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw if str(item).strip()), ()
    if isinstance(raw, dict):
        include = raw.get("include") or raw.get("enable") or []
        exclude = raw.get("exclude") or raw.get("disable") or []
        return (
            tuple(str(item) for item in include if str(item).strip()),
            tuple(str(item) for item in exclude if str(item).strip()),
        )
    return (), ()


@dataclass
class NativeObservabilityPlugin(ObservabilityPlugin):
    """Project kernel transitions to native ``events.jsonl`` (library-standard, read mode)."""

    plugin_id: str = "native_observability@v1"
    implements = ["observability"]
    FILTERS_BY_CATEGORY: ClassVar[bool] = True  # categories_include / categories_exclude
    transforms: list = field(default_factory=lambda: [NativeObservabilityTransform()])
    emitters: list[EventEmitter] = field(default_factory=list)
    context: TransformContext = field(default_factory=TransformContext)
    # Session-wide registry passed into every per-agent TransformContext (delegate/reply pairs).
    shared: dict = field(default_factory=dict)
    mas_id: str = ""
    # Override only — every real TransitionEvent already carries its own
    # session_id/task_id (see mas.runtime.driver.driver.KernelDriver.session_id),
    # which on_transition below prefers. This field only still matters for a
    # caller that explicitly wants every record stamped with one fixed value
    # regardless of what transitions report.
    session_id: str = ""
    categories_include: tuple[str, ...] = ()
    categories_exclude: tuple[str, ...] = ()
    _fanout: FanOutEmitter | None = field(default=None, init=False)
    _ctx_by_agent: dict[str, TransformContext] = field(default_factory=dict, init=False)
    # This plugin instance is shared across every agent in a multi-agent run
    # (see setup_shared_obs) and each agent gets its own async plugin-dispatch
    # worker thread (ObservabilityOperator.enable_async_plugins), so
    # on_transition() runs concurrently from N threads. _ctx_by_agent and
    # self.context.mas_call_id below are cross-agent shared state; guard their
    # read-modify-write with a lock so a delegate's context isn't created (and
    # permanently miss mas_call_id) in the window before the "mas" pseudo-agent's
    # own thread has propagated it.
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        if self.emitters:
            self._fanout = FanOutEmitter(*self.emitters)
        # The base context and every per-agent context share one registry.
        self.context.shared = self.shared
        bind_sink(self)

    def write_record(self, record: dict) -> None:
        """Write a record a library published (an identity event) to the run's JSONL, category from its source.

        The live stream already has it: ``publish_record`` put it there.
        """
        event = record
        try:
            rec = {
                **event,
                "category": event.get("source") or "event",
                "timestamp": event["ts"] / 1000 if isinstance(event.get("ts"), int) else time.time(),
                "run_id": self.context.run_id,
                "mas_id": self.mas_id,
            }
            if self._category_allowed(rec) and self._fanout is not None:
                self._fanout.emit(_plain(rec))  # type: ignore[arg-type]
        except Exception:
            _logger.debug("record write failed", exc_info=True)

    def emit(self, event: TransportEvent) -> None:
        """Transport bus sink: write one native record to JSONL and the stream."""
        try:
            rec = event.to_record()
            rec.setdefault("run_id", self.context.run_id)
            rec.setdefault("mas_id", self.mas_id)
            if not self._category_allowed(rec):
                return
            rec = _plain(rec)  # type: ignore[assignment]
            if self._fanout is not None:
                self._fanout.emit(rec)
            publish_event(rec)
        except Exception:
            _logger.debug("transport event emit failed", exc_info=True)

    def events_jsonl_path(self) -> Path | None:
        for emitter in self.emitters:
            if isinstance(emitter, JsonlFileEmitter):
                return Path(emitter.path)
        return None

    def _ctx_for(self, agent_id: str) -> TransformContext:
        """Per-agent TransformContext.

        A single plugin set is shared across every agent in a multi-agent run
        (see ``setup_shared_obs``), but each agent runs its own turns with its
        own session/correlation state (exec_call_id, call-id pairing, dedup
        sets).  Sharing one context would cross-contaminate that state — a
        delegated sub-agent's ``user_input`` would reset the entry agent's
        tracking — and stamp every record with the entry agent's id.  Keep one
        context per agent so records carry the correct ``agent_id`` and each
        agent's ``*_start``/``*_end`` pairing stays isolated.

        Run-global scope (``run_id``, ``mas_call_id``) is seeded from the shared
        base context so that, e.g., every agent's ``execution_start`` parents to
        the same MAS call — those values are not per-agent.

        Concurrent agents each dispatch on their own async worker thread (see
        ``_lock``'s field comment), so the check-then-create and the
        ``mas_call_id`` backfill below must be atomic: without the lock, two
        threads can race in the window before ``mas_call_start`` has
        propagated, and whichever agent's context got created first is stuck
        with a permanently empty ``mas_call_id`` (only the *next* access would
        have backfilled it).
        """
        key = agent_id or self.context.agent_id or "agent"
        with self._lock:
            ctx = self._ctx_by_agent.get(key)
            if ctx is None:
                ctx = TransformContext(
                    agent_id=key,
                    run_id=self.context.run_id,
                    mas_call_id=self.context.mas_call_id,
                    shared=self.shared,
                )
                self._ctx_by_agent[key] = ctx
            elif self.context.mas_call_id and not ctx.mas_call_id:
                # MAS call opened after this agent's context was created.
                ctx.mas_call_id = self.context.mas_call_id
            return ctx

    def on_transition(self, event: TransitionEvent) -> None:
        ctx = self._ctx_for(event.agent_id)
        for rec in project_transition(
            event,
            transforms=self.transforms,
            ctx=ctx,
            mas_id=self.mas_id,
            session_id=event.session_id or self.session_id,
            task_id=event.task_id,
        ):
            if not self._category_allowed(rec):
                continue
            rec = _plain(rec)  # type: ignore[assignment]
            if self._fanout is not None:
                self._fanout.emit(rec)
            try:
                publish_event(rec)
            except Exception:
                _logger.debug("event stream publish failed", exc_info=True)
        # Propagate run-global MAS call id back to the shared base so contexts
        # created for other agents afterwards inherit it (mas_call_start is
        # emitted on the "mas" pseudo-agent, before sub-agent contexts exist).
        with self._lock:
            if ctx.mas_call_id and not self.context.mas_call_id:
                self.context.mas_call_id = ctx.mas_call_id

    def _category_allowed(self, rec: dict) -> bool:
        category = str(rec.get("category") or rec.get("kind") or "")
        if self.categories_exclude and any(
            category == item or category.startswith(f"{item}.") or rec.get("kind") == item
            for item in self.categories_exclude
        ):
            return False
        if not self.categories_include:
            return True
        return any(
            category == item or category.startswith(f"{item}.") or rec.get("kind") == item
            for item in self.categories_include
        )

    def flush(self) -> None:
        if self._fanout:
            self._fanout.flush()

    def close(self) -> None:
        unbind_sink(self)
        if self._fanout:
            self._fanout.close()

    @classmethod
    def from_binding(
        cls,
        binding: ObservabilityBinding,
        *,
        base_dir: str | Path,
        agent_id: str,
        apis: object | None = None,
    ) -> "NativeObservabilityPlugin":
        base_path = Path(base_dir)
        native_cfg = plugin_cfg(binding.plugin_configs, NATIVE_SINK_NAMES)
        events_path = Path(binding.events_file) if binding.events_file else base_path / "traces" / "events.jsonl"
        if native_cfg.get("path"):
            p = Path(str(native_cfg["path"]))
            events_path = p if p.is_absolute() else (base_path / p).resolve()
        else:
            events_path = events_path if events_path.is_absolute() else events_path.resolve()

        emitters = []
        if binding.stdout:
            emitters.append(StdoutJsonlEmitter())
        max_bytes = native_cfg.get("max_bytes")
        if max_bytes is not None and (isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1):
            raise ValueError(
                f"observability.native.max_bytes must be an integer >= 1, got {max_bytes!r}; leave it out for no cap"
            )
        emitters.insert(
            0,
            JsonlFileEmitter(
                events_path,
                compression=str(native_cfg.get("compression") or "zstd"),
                level=int(native_cfg.get("compression_level") or DEFAULT_LEVEL),
                max_bytes=max_bytes,
            ),
        )

        include, exclude = _parse_categories(native_cfg.get("categories"))
        mas_id = str(native_cfg.get("app_name") or native_cfg.get("mas_id") or "")
        return cls(
            transforms=[NativeObservabilityTransform()],
            emitters=emitters,
            context=TransformContext(agent_id=agent_id, run_id=""),
            mas_id=mas_id,
            categories_include=include,
            categories_exclude=exclude,
        )


__all__ = ["NativeObservabilityPlugin"]
