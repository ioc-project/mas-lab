#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""spec.activation names a library plugin. The host lives in library-standard."""

from __future__ import annotations

from typing import Any

from mas.runtime.boundary.activation import Activation


def activation_plugin_class(name: str) -> type | None:
    """The registered activation plugin class named ``name``, if any."""
    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("activation", name)
    if info is None:
        return None
    return info.load_class()


def fill_activation_binding(raw: Any) -> dict[str, Any]:
    """Normalize ``spec.activation`` and fill ``when_busy`` from the named plugin."""
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding, plugin_binding_id

    if raw is None:
        binding: dict[str, Any] = {"type": "on-delegation", "params": {}}
    else:
        binding = normalize_plugin_binding(raw, field="spec.activation")
        name = plugin_binding_id(binding, field="spec.activation") or "on-delegation"
        binding["type"] = name
    params = dict(binding.get("params") or {})
    name = str(binding.get("type") or "on-delegation")
    cls = activation_plugin_class(name)
    default = str(getattr(cls, "when_busy_default", "queue") or "queue") if cls is not None else "queue"
    params.setdefault("when_busy", default)
    binding["params"] = params
    return binding


def activation_binding(manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    """``spec.activation`` as ``{type, params}``, or None when the spec names none (on-delegation)."""
    raw = ((manifest or {}).get("spec") or {}).get("activation")
    if raw is None:
        return None
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    return normalize_plugin_binding(raw, field="spec.activation")


def activation_from_spec(manifest: dict[str, Any] | None) -> Activation:
    """The activation plugin the spec names, or the registered on-delegation plugin when the key is absent."""
    from mas.runtime.registry import get_registry
    from mas.runtime.spec.plugin_binding import normalize_plugin_binding

    raw = ((manifest or {}).get("spec") or {}).get("activation")
    binding = (
        {"type": "on-delegation", "params": {}}
        if raw is None
        else normalize_plugin_binding(raw, field="spec.activation")
    )

    try:
        return get_registry().create("activation", binding=binding)
    except KeyError:
        if str(binding.get("type") or "") not in {"", "on-delegation"}:
            raise
        from mas.library.standard.plugins.activation.on_delegation import OnDelegation

        params = binding.get("params") if isinstance(binding.get("params"), dict) else {}
        return OnDelegation(**params)
