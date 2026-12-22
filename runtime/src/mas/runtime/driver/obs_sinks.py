#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The observability sinks of a run.

Plugin construction lives here, and only here: callers receive an ``ObservabilityBinding`` (pure data, ``spec.obs``) and
hand it to :func:`build_observability_plugin_set` / :func:`attach_observability_plugin_set`. The second half is the
records that are not kernel transitions: one input (:func:`publish_record`) for every library, delivered to the live
process stream and to ``on_record`` of every sink bound for the run.
"""

from __future__ import annotations

import logging
import threading
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mas.runtime import hostenv
from mas.runtime.contracts.events import publish_event
from mas.runtime.contracts.observability import ObservabilityPlugin
from mas.runtime.contracts.resource_probe import ResourceProbeError, new_resource_probe
from mas.runtime.contracts.sink_dispatcher import SinkStats, new_sink_dispatcher
from mas.runtime.doors import api_for
from mas.runtime.registry import get_registry
from mas.runtime.spec.obs import ObservabilityBinding
from mas.runtime.transport.config import ProtocolTransportConfig, TransportObservabilityConfig
from mas.runtime.transport.emit import bind_config

if TYPE_CHECKING:
    from mas.runtime.driver.instance import RuntimeInstance
    from mas.runtime.driver.obs_tap import ObservabilityOperator

_logger = logging.getLogger(__name__)


def _load_observability_plugin(
    name: str,
    binding: ObservabilityBinding,
    *,
    base_dir: Path,
    agent_id: str,
) -> ObservabilityPlugin | None:
    variant = get_registry().resolve_by_type("observability", name)
    if variant is None:
        return None

    plugin_cls = variant.load_class()
    builder = getattr(plugin_cls, "from_binding", None)
    apis = api_for("observability", plugin_cls, name, context={"agent_id": agent_id})
    if callable(builder):
        return builder(binding, base_dir=base_dir, agent_id=agent_id, apis=apis)
    return plugin_cls()


def build_observability_plugins(
    binding: ObservabilityBinding,
    *,
    base_dir: Path,
    agent_id: str | None = None,
) -> list[ObservabilityPlugin]:
    resolved_agent_id = agent_id or ""
    names = list(binding.plugins)

    plugins: list[ObservabilityPlugin] = []
    for name in names:
        plugin = _load_observability_plugin(name, binding, base_dir=base_dir, agent_id=resolved_agent_id)
        if plugin is not None:
            plugins.append(plugin)
    return plugins


@dataclass
class ObsPluginSet:
    """Lifecycle wrapper for a set of instantiated observability plugins."""

    plugins: list[ObservabilityPlugin] = field(default_factory=list)
    _operator: ObservabilityOperator | None = field(default=None, init=False, repr=False)
    _all_operators: list = field(default_factory=list, init=False, repr=False)
    _mas_call_id: str = field(default="", init=False, repr=False)
    _run_started: bool = field(default=False, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    # Hand every plugin a ``sys_stats`` record when the run closes. Off unless asked: True, or ``None`` and the
    # host sets ``MAS_SYS_STATS=1``. The record adds a line to every trace, so it is opt-in.
    sys_stats: bool | None = None
    # Parameters of the sink dispatcher the operators of this set get (capacity, overflow, timeout_s).
    dispatch: dict = field(default_factory=dict)

    def _sink_stats(self) -> dict[str, SinkStats]:
        """What every sink got, summed over the operators of this set."""
        total: dict[str, SinkStats] = {}
        for op in self._all_operators:
            for name, stats in op.sinks.stats().items():
                mine = total.setdefault(name, SinkStats())
                for counter in vars(stats):
                    setattr(mine, counter, getattr(mine, counter) + getattr(stats, counter))
        return total

    def _report_losses(self) -> None:
        """One ``sink_losses`` record for the sinks that dropped, failed on or timed out on what they were given."""
        lost = {
            name: {key: n for key, n in vars(stats).items() if key != "delivered" and n}
            for name, stats in self._sink_stats().items()
            if stats.dropped or stats.failed or stats.timed_out
        }
        if lost:
            note_sink_losses(lost)
            publish_record({"kind": "sink_losses", "sinks": lost})

    def subscribe_to(self, op: ObservabilityOperator, *, agent_id: str, run_id: str = "") -> None:
        if op in self._all_operators:
            return
        if self.dispatch and not len(op.sinks):
            op.sinks = new_sink_dispatcher(**self.dispatch)
        for plugin in self.plugins:
            op.subscribe(plugin)
        op.sinks.start()
        op.set_context(agent_id=agent_id, run_id=run_id or hostenv.get("UI_RUN_ID", ""))
        self._all_operators.append(op)
        if self._operator is None:
            self._operator = op

    def begin_run(self, op: ObservabilityOperator) -> None:
        if self._run_started:
            return
        self._run_started = True
        self._operator = op
        if op not in self._all_operators:
            self._all_operators.append(op)
        self._mas_call_id = str(uuid.uuid4())
        op.push_call_frame(self._mas_call_id)
        op.record_session("mas_call_start", call_id=self._mas_call_id)
        # record_session dispatches asynchronously (the sinks were started
        # by subscribe_to), so without draining here there is
        # no happens-before guarantee that mas_call_start has actually been
        # processed — and so no guarantee the shared plugin's run-global
        # mas_call_id has propagated — before any agent's own turn starts.
        # Every delegated agent's own async worker thread reads that shared
        # state; racing ahead of it
        # left a delegate's very first execution_start permanently missing
        # its parent_call_id. Draining here (once, at setup, off the hot
        # path) establishes that ordering for every agent sharing this set.
        op.sinks.drain()

    def end_run(self, status: str = "success", error: str = "") -> None:
        """Close the run's call span; ``status`` is how the run ended (success, error, timeout, cancelled)."""
        op = self._operator
        if op is None or not self._mas_call_id:
            return
        fields: dict = {"error": error} if error else {}
        dropped = {name: stats.dropped for name, stats in self._sink_stats().items() if stats.dropped}
        if dropped:
            fields["sink_drops"] = dropped  # what the sinks lost so far; the sink_losses record at close has the rest
        op.record_session("mas_call_end", call_id=self._mas_call_id, status=status, **fields)
        op.pop_call_frame(self._mas_call_id)
        self._mas_call_id = ""
        self._run_started = False

    def flush(self) -> None:
        for op in self._all_operators:
            op.sinks.drain()
        for plugin in self.plugins:
            plugin.flush()

    def _record_sys_stats(self) -> None:
        """Hand every plugin the ``sys_stats`` record: peak memory and CPU time of this process and its children.

        The numbers are process-wide peaks since the process started, not this run's own consumption: with several
        runs in one process (a controller, a benchmark worker) each reports the largest of them so far.
        Only when ``sys_stats`` is on (the field, or ``MAS_SYS_STATS`` in the host environment).
        """
        enabled = self.sys_stats
        if enabled is None:
            enabled = str(hostenv.get("MAS_SYS_STATS", "") or "").strip().lower() in {"1", "true", "yes", "on"}
        if not enabled:
            return
        try:
            record = new_resource_probe().sys_stats()
        except ResourceProbeError:
            return  # no probe installed: the record is optional
        if record is None:
            return
        if self._mas_call_id:
            record["parent_call_id"] = self._mas_call_id
        for plugin in self.plugins:
            try:
                plugin.on_record(dict(record))
            except Exception:
                _logger.debug("observability plugin failed on the sys_stats record", exc_info=True)

    def close(self, status: str = "success", error: str = "") -> None:
        if self._closed:
            return
        self._closed = True
        self._record_sys_stats()  # before the run's call span closes: the record is a child of it
        self.end_run(status, error)
        self.flush()
        self._report_losses()
        for plugin in self.plugins:
            plugin.close()
        for op in self._all_operators:
            op.sinks.close()
            for plugin in self.plugins:
                op.unsubscribe(plugin)


def _transport_plugin_defaults() -> dict[str, ProtocolTransportConfig]:
    registry = get_registry()
    out: dict[str, ProtocolTransportConfig] = {}
    for entry in registry.get_by_category("transport_classifier"):
        attrs = entry.attributes or {}
        name = entry.urn.rsplit(".", 1)[-1]
        out[name] = ProtocolTransportConfig(
            sdk_spans=bool(attrs.get("default_sdk_spans", False)),
            propagate_metadata=bool(attrs.get("default_propagate_metadata", False)),
        )
    return out


def bind_transport(config: TransportObservabilityConfig) -> None:
    defaults = _transport_plugin_defaults()
    known = set(defaults)
    unknown = sorted(set(config.protocols) - known)
    if unknown and config.present:
        raise ValueError(
            f"unknown transport protocol(s) {unknown}; register a transport_classifier plugin or omit them"
        )
    merged = TransportObservabilityConfig(
        present=config.present,
        defaults=config.defaults,
        protocols=config.protocols,
        plugin_defaults={**defaults, **dict(config.plugin_defaults)},
    )
    bind_config(merged)


def _resolved_transport(binding: ObservabilityBinding) -> TransportObservabilityConfig:
    if not binding.transport.present and binding.plugins:
        return TransportObservabilityConfig.from_plugins(binding.plugins, binding.plugin_configs)
    return binding.transport


def bind_transport_if_idle(binding: ObservabilityBinding | None) -> None:
    """Embedders: bind the process bus from *binding* unless one is already bound.

    Never turns the bus off. A child instance built without a binding, or with its
    own spec, must not undo or replace what the session setup installed.
    """
    from mas.runtime.transport.emit import is_enabled

    if binding is None or is_enabled():
        return
    bind_transport(_resolved_transport(binding))


def build_observability_plugin_set(
    binding: ObservabilityBinding | None,
    *,
    base_dir: Path,
    agent_id: str | None = None,
) -> ObsPluginSet | None:
    """Build one :class:`ObsPluginSet` from *binding*, or ``None`` if there's
    nothing to build (no binding, or a binding with an explicitly empty
    plugin list).

    This is the only function that should ever turn an ``ObservabilityBinding``
    into instantiated plugins. Callers that need the set attached to one or
    more :class:`~mas.runtime.driver.instance.RuntimeInstance` should follow
    up with :func:`attach_observability_plugin_set`.
    """
    if binding is None:
        bind_transport(TransportObservabilityConfig())
        return None
    binding = replace(binding, transport=_resolved_transport(binding))
    # Always bound: a run with no transport config must turn the process bus off, not inherit the last run's.
    bind_transport(binding.transport)
    if not binding.plugins:
        return None
    plugins = build_observability_plugins(binding, base_dir=base_dir, agent_id=agent_id or "")
    return ObsPluginSet(plugins=plugins, dispatch=dict(binding.dispatch))


def attach_observability_plugin_set(
    plugin_set: ObsPluginSet,
    instance: "RuntimeInstance",
    *,
    agent_id: str,
    begin_run: bool = True,
) -> None:
    """Subscribe *plugin_set* to *instance*'s operator and record it on the
    instance. A no-op (beyond recording the set) if observability is
    explicitly disabled on this instance (``driver.observability is None``)
    — never re-enables what was deliberately turned off.

    ``begin_run`` is safe to pass ``True`` from every caller sharing one
    *plugin_set* across several instances: :meth:`ObsPluginSet.begin_run` is
    itself idempotent, so only the first attach actually starts the run.
    """
    driver = instance.driver
    op = driver.observability
    instance.obs_plugin_set = plugin_set
    if op is None:
        return
    from mas.runtime.driver.obs_tap import ObservabilityOperator

    if not isinstance(op, ObservabilityOperator):
        op = ObservabilityOperator()
        driver.observability = op
    plugin_set.subscribe_to(op, agent_id=agent_id)
    if begin_run:
        plugin_set.begin_run(op)


_bound: ContextVar[tuple[ObservabilityPlugin, ...]] = ContextVar("mas_record_plugins", default=())


_bound_process: list[ObservabilityPlugin] = []


_losses: dict[str, dict[str, int]] = {}


_losses_lock = threading.Lock()


def note_sink_losses(lost: dict[str, dict[str, int]]) -> None:
    """Add what sinks dropped, failed on or timed out on to the process total (``sink_losses_total``)."""
    with _losses_lock:
        for sink, counts in lost.items():
            mine = _losses.setdefault(sink, {})
            for key, n in counts.items():
                mine[key] = mine.get(key, 0) + n


def sink_losses_total() -> dict[str, dict[str, int]]:
    """What the sinks of this process lost so far, by sink then counter (a copy). A run's result is the difference
    between two readings, so a caller that wants one run's losses reads before and after it."""
    with _losses_lock:
        return {sink: dict(counts) for sink, counts in _losses.items()}


def bind_plugin(plugin: ObservabilityPlugin) -> None:
    """Deliver records to ``plugin`` (one run's context, and the process fallback for threads that lost it)."""
    _bound.set((*_bound.get(), plugin))
    _bound_process.append(plugin)


def unbind_plugin(plugin: ObservabilityPlugin) -> None:
    """Undo one :func:`bind_plugin`."""
    current = list(_bound.get())
    if plugin in current:
        current.remove(plugin)
        _bound.set(tuple(current))
    if plugin in _bound_process:
        _bound_process.remove(plugin)


def publish_record(record: dict[str, Any]) -> None:
    """Publish ``record`` on the live stream and deliver it once to each bound observability plugin.

    Plugins bound in this context (one run of a lab) get it alone; with none, every process-wide plugin does.
    """
    publish_event(record)
    seen: list[ObservabilityPlugin] = []
    for plugin in _bound.get() or tuple(_bound_process):
        if any(plugin is done for done in seen):
            continue
        seen.append(plugin)
        try:
            plugin.on_record(record)
        except Exception:
            _logger.debug("observability plugin failed on a record", exc_info=True)
