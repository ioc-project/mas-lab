#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Find the memory backend that serves an address, and open it.

A ``memory`` plugin names the URL schemes it serves in its ``library.yaml`` row (``attributes.url_schemes``). Nothing
here names a backend: an installed library adds one by declaring a scheme, and the runtime never changes.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from mas.runtime.contracts.memory_contract import MemoryBinding, MemoryContract
from mas.runtime.registry import get_registry

#: The address of a memory nothing was bound to: a file private to the agent. Like ``local:`` for communication, it
#: needs nothing set up.
DEFAULT_URL = "sqlite:"


def memory_schemes() -> dict[str, str]:
    """``{scheme: plugin urn}`` for every installed ``memory`` plugin that declares ``url_schemes``."""
    found: dict[str, str] = {}
    for entry in get_registry().get_by_category("memory"):
        schemes = (entry.attributes or {}).get("url_schemes")
        if isinstance(schemes, dict):
            for scheme in schemes:
                key = str(scheme).lower()
                if key in found and found[key] != entry.urn:
                    raise ValueError(
                        f"the memory plugins {found[key]} and {entry.urn} both serve {key!r}: an address would go to "
                        "either one. Uninstall one, or change its url_schemes"
                    )
                found[key] = entry.urn
    return found


def scheme_of(url: str) -> str:
    return urlsplit(url).scheme.lower()


def plugin_for(binding: MemoryBinding) -> str:
    """The URN of the memory plugin that serves *binding*.

    A row that names a ``plugin`` (its name or its URN) gets that plugin, whatever its address looks like: the plugin
    reads the address itself. Without one, the scheme of the address chooses (a row with neither is ``sqlite:``).
    Anything that matches no installed plugin, or two, is an error that says what is installed."""
    registry = get_registry()
    if binding.plugin:
        hits = registry.entries_named(binding.plugin, "memory")
        if len(hits) > 1:
            urns = ", ".join(sorted(entry.urn for entry in hits))
            raise ValueError(
                f"memory {binding.name!r}: the plugin name {binding.plugin!r} is ambiguous ({urns}); write the URN"
            )
        if not hits:
            installed = ", ".join(
                sorted(f"{entry.urn} ({', '.join(entry.shortcuts)})" for entry in registry.get_by_category("memory"))
            )
            raise ValueError(
                f"memory {binding.name!r}: no installed memory plugin is named {binding.plugin!r} "
                f"(installed: {installed or 'none'}). Install the library that provides it"
            )
        return hits[0].urn
    scheme = scheme_of(binding.url or DEFAULT_URL)
    schemes = memory_schemes()
    urn = schemes.get(scheme)
    if urn is None:
        served = ", ".join(sorted(schemes)) or "none installed"
        raise ValueError(
            f"memory {binding.name!r}: no installed memory plugin serves {scheme or 'a URL with no scheme'!r} "
            f"(served: {served}). Install the library that does, bind another address, or name the plugin"
        )
    return urn


def open_memory(binding: MemoryBinding) -> MemoryContract:
    """The backend that serves *binding*, built from it."""
    entry = get_registry().get_entry(plugin_for(binding))
    cls = entry.resolve().load_class()
    if binding.url or binding.plugin:
        return cls.from_binding(binding)
    return cls.from_binding(MemoryBinding(**{**binding.__dict__, "url": DEFAULT_URL}))
