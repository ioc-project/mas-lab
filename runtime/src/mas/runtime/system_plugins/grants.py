#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which system plugins an agent is granted: the names in its spec, resolved against the registry.

A plugin loads only when it is named: in ``spec.system_plugins`` or in the list the host requests. There are no
implicit grants; a host that wants a default (for example ``inbox`` for a queueing receive API) names it.
``enabled: false`` turns a named plugin off. A plugin nobody names is never imported. ``{kind: system, name}``
entries in ``spec.tools`` are the deprecated spelling of the same grant: they resolve to the same plugin and warn
once; the same plugin named in both places takes the ``spec.system_plugins`` entry.

The runtime reads grants to gate what an agent may do (:func:`settings_for_capability`); the host that constructs
and binds the granted plugins is the ``library-standard`` one (``lib/system_plugin_host.py``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.tool_provider import ManifestToolLoadError
from mas.runtime.deprecation import warn_deprecated_once
from mas.runtime.registry import PluginEntry, get_registry

SYSTEM_PLUGIN = "system_plugin"


def parse_system_plugin_item(item: Any) -> tuple[str, dict[str, Any]]:
    """A name, or a one-key ``{name: settings}`` mapping."""
    message = "system plugin item is a plugin id or a one-key config object"
    if isinstance(item, str):
        name = item.strip()
        if not name:
            raise ManifestToolLoadError(message)
        return name, {}
    if isinstance(item, dict) and len(item) == 1:
        name, raw = next(iter(item.items()))
        name = str(name).strip()
        if not name:
            raise ManifestToolLoadError(message)
        if raw is None:
            return name, {}
        if not isinstance(raw, dict):
            raise ManifestToolLoadError(message)
        return name, dict(raw)
    raise ManifestToolLoadError(message)


def _entry(name: str) -> PluginEntry | None:
    """The ``system_plugin`` row *name* stands for: its URN, a shortcut or an alias, matched exactly.

    A row may list names it used to have in its ``deprecated_names`` attribute: they still resolve, with a warning.
    """
    registry = get_registry()
    hits = registry.entries_named(name, SYSTEM_PLUGIN)
    if len(hits) > 1:
        raise ManifestToolLoadError(f"system plugin name {name!r} is ambiguous: {sorted(e.urn for e in hits)}")
    if not hits:
        return None
    entry = hits[0]
    key = name.strip().lower()
    if key in {str(old).lower() for old in entry.attributes.get("deprecated_names") or ()}:
        warn_deprecated_once("plugin.name", f"{name!r} is now {entry.urn.rsplit('.', 1)[-1]!r}.", key=key)
    return entry


def _known_names() -> list[str]:
    return get_registry().list_names(SYSTEM_PLUGIN)


def require_entry(name: str) -> PluginEntry:
    """The ``system_plugin`` row *name* stands for; an unknown name is a load error."""
    entry = _entry(name)
    if entry is None:
        raise ManifestToolLoadError(f"unknown system plugin(s) {[name]!r}; available: {_known_names()}")
    return entry


@dataclass
class Grant:
    """One plugin the agent named: its row, its settings and whether it is turned off."""

    entry: PluginEntry
    settings: dict[str, Any]
    enabled: bool = True


def grants(spec: Mapping[str, Any], *, host_requested: Iterable[str] = ()) -> dict[str, Grant]:
    """The plugins an agent names, by URN. Unknown names raise, so a typo in ``enabled: false`` is not silent.

    Order of precedence for one plugin: ``spec.system_plugins`` > deprecated ``{kind: system}`` entry of
    ``spec.tools`` > host request. The last entry for a plugin within one list wins.
    """
    out: dict[str, Grant] = {}

    def _put(name: str, settings: dict[str, Any]) -> None:
        entry = require_entry(name)
        params = {key: value for key, value in settings.items() if key != "enabled"}
        out[entry.urn] = Grant(entry=entry, settings=params, enabled=settings.get("enabled") is not False)

    for name in (str(n).strip() for n in host_requested):
        if name:
            _put(name, {})
    for raw in spec.get("tools") or ():
        if isinstance(raw, dict) and raw.get("kind") == "system":
            name = str(raw.get("name") or "").strip()
            if not name:
                raise ManifestToolLoadError(
                    "spec.tools {kind: system} entry needs a name; list the plugin in spec.system_plugins"
                )
            warn_deprecated_once("manifest.agent.tools-kind-system", f"Plugin: {name!r}.", key=name)
            settings = dict(raw.get("params") or {})
            if raw.get("enabled") is False:
                settings["enabled"] = False
            _put(name, settings)
    for item in spec.get("system_plugins") or ():
        name, settings = parse_system_plugin_item(item)
        # the new key wins over the deprecated spelling and the host; within the key, the last entry wins
        _put(name, settings)
    return out


def settings_for_capability(spec: Mapping[str, Any] | None, capability: str) -> dict[str, Any] | None:
    """Settings of a granted system plugin whose registry row has this ``capability``, or ``None``.

    An unknown or malformed grant raises :class:`ManifestToolLoadError`, the same as ``load_system_plugins``.
    """
    named = grants(dict(spec or {}))
    for grant in named.values():
        if str(grant.entry.attributes.get("capability") or "") != capability:
            continue
        return dict(grant.settings) if grant.enabled else None
    return None


SPAWN_SUBAGENT_TOOL = "spawn_subagent"


CREATE_SUBAGENT_TOOL = "create_subagent"


STOP_SUBAGENT_TOOL = "stop_subagent"


SPAWN_SUBAGENT_NAMES = frozenset({SPAWN_SUBAGENT_TOOL, CREATE_SUBAGENT_TOOL, STOP_SUBAGENT_TOOL})


CONTROL_TOOLS = frozenset(
    {
        "pause_session",
        "list_checkpoints",
        "inspect_session",
        "navigate_checkpoint",
        "cancel_inflight",
        "run_control_script",
    }
)


def is_spawn_subagent_enabled(spec: dict[str, Any] | None) -> bool:
    """True when the bound spec grants the subagents system plugin."""
    return spawn_subagent_params(spec) is not None


def spawn_subagent_params(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """Settings of the granted subagents plugin, or ``None``.

    Name ``subagents`` (or its ``create_subagent`` shortcut) in
    ``spec.system_plugins``. No grant means the agent cannot spawn.
    Settings (``templates``, ``max_spawns``, ``max_depth``) live on that grant.
    """

    return settings_for_capability(spec, "orchestration")


def is_control_tools_enabled(spec: dict[str, Any] | None) -> bool:
    """True when the bound spec grants the control system plugin."""

    return settings_for_capability(spec, "control") is not None
