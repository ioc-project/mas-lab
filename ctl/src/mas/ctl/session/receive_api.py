#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.communication.receive_api`` names a library plugin. The host lives in library-standard."""

from __future__ import annotations

import copy
from typing import Any

from mas.runtime.boundary.receive_api import ReceiveApi

FIELD = "spec.communication.receive_api"
DEFAULT = "on-delegation"


def raw_binding(spec: Any) -> Any:
    """The ``communication.receive_api`` value of an agent spec; absent, the one its ``turn_end`` needs, else None."""
    communication = spec.get("communication") if isinstance(spec, dict) else None
    raw = communication.get("receive_api") if isinstance(communication, dict) else None
    if raw is None and isinstance(spec, dict) and spec.get("turn_end") is not None:
        from mas.library.standard.lib.comm.turn_end import RECEIVE_API

        return copy.deepcopy(RECEIVE_API)
    return raw


def receive_plugin_class(name: str) -> type | None:
    """The registered receive API plugin class named ``name``, if any."""
    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("receive_api", name)
    if info is None:
        return None
    return info.load_class()


def fill_receive_binding(raw: Any) -> dict[str, Any]:
    """Normalize ``communication.receive_api`` and fill ``when_busy`` from the named plugin."""
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding, plugin_binding_id

    if raw is None:
        binding: dict[str, Any] = {"type": DEFAULT, "params": {}}
    else:
        binding = normalize_plugin_binding(raw, field=FIELD)
        binding["type"] = plugin_binding_id(binding, field=FIELD) or DEFAULT
    params = dict(binding.get("params") or {})
    cls = receive_plugin_class(str(binding["type"]))
    default = str(getattr(cls, "when_busy_default", "queue") or "queue") if cls is not None else "queue"
    params.setdefault("when_busy", default)
    binding["params"] = params
    return binding


def receive_binding(manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    """``communication.receive_api`` as ``{type, params}``, or None when the spec names none (on-delegation)."""
    raw = raw_binding((manifest or {}).get("spec"))
    if raw is None:
        return None
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    return normalize_plugin_binding(raw, field=FIELD)


def receive_name(spec: Any) -> str | None:
    """The receive API the agent spec names (``turn_end`` names ``inbox``), or None when it names none."""
    from mas.runtime.spec.plugin_binding import plugin_binding_id

    return plugin_binding_id(raw_binding(spec), field=FIELD) or None


NO_INBOX = "this entry point gives the agent no inbox (chat, tui, serve and an agent run alone have none)"


def unmet_needs(spec: Any, agent_id: str, receive: str | None, *, why: str = "") -> list[str]:
    """What the agent's design pattern card ``needs`` and the agent does not have, one message each.

    ``receive`` is the agent's receive API (None: it has no inbox, ``why`` says so).
    Only ``receive_api`` and ``system_plugin`` needs are checked; a need of another type is reported, not guessed.
    """
    from mas.runtime.registry import get_registry
    from mas.runtime.spec.plugin_binding import plugin_binding_id

    raw = spec.get("design_pattern") if isinstance(spec, dict) else None
    pattern = plugin_binding_id(raw, field="spec.design_pattern")
    registry = get_registry()
    cards = registry.entries_named(pattern, "design_pattern") if pattern else []
    needs = (cards[0].attributes.get("needs") or {}) if len(cards) == 1 else {}
    out: list[str] = []
    for kind, names in needs.items():
        where = f"agent {agent_id!r}: design pattern {pattern!r} needs {kind} {' or '.join(names)}"
        if kind == "system_plugin":
            items = spec.get("system_plugins") or []
            declared = {name for item in items for name in (item if isinstance(item, dict) else {item})}
            if not declared & set(names):
                out.append(f"{where}; add it to spec.system_plugins")
            continue
        if kind != "receive_api":
            out.append(f"{where}, and MAS Lab checks needs on receive_api and system_plugin only")
            continue
        wanted = {e.urn for name in names for e in registry.entries_named(name, kind)}
        got = {e.urn for e in registry.entries_named(receive, kind)} if receive else set()
        if receive is None:
            out.append(f"{where}; {why}")
        elif not got & wanted:
            out.append(f"{where}; its receive API is {receive!r} (set spec.communication.receive_api)")
    return out


def receive_from_spec(manifest: dict[str, Any] | None) -> ReceiveApi:
    """The receive API plugin the spec names, or the registered on-delegation plugin when the key is absent."""
    from mas.runtime.registry import get_registry
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    raw = raw_binding((manifest or {}).get("spec"))
    binding = {"type": DEFAULT, "params": {}} if raw is None else normalize_plugin_binding(raw, field=FIELD)

    try:
        return get_registry().create("receive_api", binding=binding)
    except KeyError:
        if str(binding.get("type") or "") not in {"", DEFAULT}:
            raise
        from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation

        params = binding.get("params") if isinstance(binding.get("params"), dict) else {}
        return OnDelegation(**params)
