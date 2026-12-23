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


def open_memory(binding: MemoryBinding) -> MemoryContract:
    """The backend that serves ``binding.url``, built from it. An address no installed plugin serves is an error that
    lists the schemes that are served."""
    url = binding.url or DEFAULT_URL
    scheme = scheme_of(url)
    schemes = memory_schemes()
    urn = schemes.get(scheme)
    if urn is None:
        served = ", ".join(sorted(schemes)) or "none installed"
        raise ValueError(
            f"memory {binding.name!r}: no installed memory plugin serves {scheme or 'a URL with no scheme'!r} "
            f"(served: {served}). Install the library that does, or bind another address"
        )
    entry = get_registry().get_entry(urn)
    cls = entry.resolve().load_class()
    return cls.from_binding(binding if binding.url else MemoryBinding(**{**binding.__dict__, "url": url}))
