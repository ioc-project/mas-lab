#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure spec parsers for agent observability — runtime-owned, no ctl dependency."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mas.runtime.transport.config import TransportObservabilityConfig


class SpecBindingError(ValueError):
    """An agent spec binding (observability, governance, context sources) violates the v2 contract."""


def normalize_obs_plugin(name: str) -> str:
    """Return trimmed plugin id — hyphens normalized to underscores."""
    return (name or "").strip().replace("-", "_")


def _resolve_path_cfg(cfg: dict[str, Any]) -> str | None:
    """Resolve first non-empty path-like field (inline or env) from plugin config."""
    for key in ("path", "output_path", "events_file", "file_export_path"):
        val = cfg.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


def _parse_obs_list(
    items: list[Any],
) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, Any]]:
    """Plugin ids, their configs and the ``dispatch`` entry (how the sinks are fed; it is not a sink)."""
    plugins: list[str] = []
    configs: dict[str, dict[str, Any]] = {}
    dispatch: dict[str, Any] = {}
    for item in items:
        if isinstance(item, str):
            plugins.append(normalize_obs_plugin(item))
        elif isinstance(item, dict):
            for raw_name, cfg in item.items():
                name = normalize_obs_plugin(str(raw_name))
                if name == "dispatch":
                    dispatch.update(cfg or {})
                    continue
                plugins.append(name)
                if isinstance(cfg, dict):
                    configs[name] = dict(cfg)
        else:
            raise SpecBindingError(f"observability list entries must be str or dict, got {type(item).__name__}")
    return plugins, configs, dispatch


def parse_obs_spec(raw: list | None) -> ObservabilityBinding:
    """Parse ``spec.observability`` — must be a list or absent."""
    # Imported here: the transport config reads the generated key sets of this package.
    from mas.runtime.transport.config import TransportObservabilityConfig

    if raw is None:
        return ObservabilityBinding(plugins=[])

    if not isinstance(raw, list):
        raise SpecBindingError(f"spec.observability must be a list, got {type(raw).__name__}")

    plugins, configs, dispatch = _parse_obs_list(raw)
    if any(name == "transport" or name.endswith(".transport") for name in plugins):
        raise SpecBindingError(
            "transport is not an observability plugin; set capture on native.transport and projection on otel.transport"
        )

    events_file: str | None = None
    otlp_endpoint: str | None = None
    for cfg in configs.values():
        path = _resolve_path_cfg(cfg)
        if path and not events_file:
            events_file = path
        if cfg.get("otlp_endpoint") and not otlp_endpoint:
            otlp_endpoint = str(cfg["otlp_endpoint"])

    return ObservabilityBinding(
        plugins=plugins,
        plugin_configs=configs,
        dispatch=dispatch,
        otlp_endpoint=otlp_endpoint,
        events_file=events_file,
        transport=TransportObservabilityConfig.from_plugins(plugins, configs),
    )


def _no_transport() -> TransportObservabilityConfig:
    from mas.runtime.transport.config import TransportObservabilityConfig

    return TransportObservabilityConfig()


@dataclass(frozen=True)
class ObservabilityBinding:
    """Parsed ``spec.observability`` — passed from ctl into RuntimeInstance.

    All fields have safe defaults so callers can construct a minimal binding
    with just the fields they care about.
    """

    # Ordered plugin names from the registry
    plugins: list[str] = field(default_factory=list)
    # Per-plugin keyword config dicts, keyed by plugin name
    plugin_configs: dict[str, dict] = field(default_factory=dict)
    # Events file path (relative or absolute string; runtime resolves against base_dir)
    events_file: str | None = None
    # Optional OTLP collector URL from the overlay (not an env-var name)
    otlp_endpoint: str | None = None
    # Whether to include message content in traces
    trace_content: bool = True
    # Emit events to stdout as well as file
    stdout: bool = False
    # Parameters of the sink dispatcher (capacity, overflow, timeout_s); empty: the plugin's defaults
    dispatch: dict = field(default_factory=dict)
    # Protocol-boundary telemetry. Follows native/otel sinks (off when neither is listed).
    transport: TransportObservabilityConfig = field(default_factory=_no_transport)

    def with_mas_id(self, mas_id: str) -> "ObservabilityBinding":
        """Stamp the MAS name onto native/otel plugin configs when blank."""
        name = str(mas_id or "").strip()
        if not name:
            return self
        if "/" in name or "\\" in name:
            raise ValueError(f"MAS app name must be a declared identity, not a filesystem path: {name!r}")
        configs = {key: dict(value) for key, value in self.plugin_configs.items()}
        for plugin in self.plugins:
            cfg = dict(configs.get(plugin) or {})
            if not str(cfg.get("app_name") or "").strip():
                cfg["app_name"] = name
            if not str(cfg.get("mas_id") or "").strip():
                cfg["mas_id"] = name
            configs[plugin] = cfg
        return replace(self, plugin_configs=configs)
