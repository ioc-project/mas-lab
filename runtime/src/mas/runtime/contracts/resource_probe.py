#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of the resource probe: what the host says this process, and the children it ran, have used.

A probe reads the operating system. :meth:`ResourceProbeContract.usage` answers a flat dict of non-negative numbers
under the names in :data:`USAGE_KEYS` (peak memory in MB and CPU time in seconds, of the process and of its ended
children) or ``{}`` where the host gives none: a probe never raises for a missing number and never makes one up. A
peak never goes down between two reads, and the dict is the caller's own (changing it changes nothing in the probe).

:meth:`ResourceProbeContract.sys_stats` is the record a run's end hands to the observability plugins
(``{"kind": "sys_stats", "agent_id", "ts", "stats"}``), or ``None`` where :meth:`usage` is empty.

``capabilities`` declares what the probe can read: ``memory``, ``cpu`` and ``children``. A capability declared
``False`` is absent from :meth:`usage`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Protocol, runtime_checkable

PLUGIN_TYPE = "resource_probe"

USAGE_KEYS = ("rss_peak_mb", "cpu_s", "children_rss_peak_mb", "children_cpu_s")
CAPABILITY_NAMES = ("memory", "cpu", "children")
#: The keys each capability gives.
CAPABILITY_KEYS = {
    "memory": ("rss_peak_mb", "children_rss_peak_mb"),
    "cpu": ("cpu_s", "children_cpu_s"),
    "children": ("children_rss_peak_mb", "children_cpu_s"),
}


class ResourceProbeError(Exception):
    """No resource probe is installed."""


def new_resource_probe(ref: Any = None) -> ResourceProbeContract:
    """A probe of the plugin *ref* names (a plugin id or ``{type, params}``); none is the default."""
    from mas.runtime.registry import get_registry
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    binding = normalize_plugin_binding(ref, field="resource_probe")
    registry = get_registry()
    name = str(binding.get("type") or registry.default_for(PLUGIN_TYPE) or "")
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        raise ResourceProbeError(f"no {PLUGIN_TYPE} plugin {name!r} is installed")
    return variant.load_class()(**dict(binding.get("params") or {}))


@runtime_checkable
class ResourceProbeContract(Protocol):
    """What a caller asks of a resource probe."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    CAPABILITIES: ClassVar[Mapping[str, bool]]

    def usage(self) -> dict[str, float]:
        """Peak memory (MB) and CPU time (s) of this process and its ended children; ``{}`` when unavailable."""

    def sys_stats(self, agent_id: str = "mas") -> dict[str, Any] | None:
        """The ``sys_stats`` record of a run's end, or ``None`` when :meth:`usage` gives no numbers."""
