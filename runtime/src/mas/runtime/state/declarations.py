#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Maps a plugin card declares as effects: ``.state.<map>`` under ``effects.writes`` (it publishes the map) or
``effects.reads`` on its library row.

A map has one publisher (the plugin that owns and writes it) or is a kernel map. Reading a map is a
dependency: the set of plugins enabled together must contain its publisher.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from mas.runtime.state.kernel_maps import KERNEL_MAPS

_PREFIX = ".state."


def _maps(entry: Any, op: str) -> list[str]:
    """The map names a card names under ``effects.<op>s``: each ``.state.<map>`` path (a deeper path names its map)."""
    effects = entry.attributes.get("effects") or {}
    names = [
        str(p)[len(_PREFIX) :].split(".", 1)[0].split("[", 1)[0]
        for p in effects.get(op) or ()
        if str(p).startswith(_PREFIX)
    ]
    return list(dict.fromkeys(n for n in names if n))


def map_findings(enabled: Sequence[Any], catalogue: Iterable[Any] = (), *, reads: bool = True) -> list[str]:
    """Messages for the plugin set *enabled* (registry entries): a kernel map published, a map with two
    publishers, and (unless *reads* is off) a read of a map nobody enabled publishes.

    The message for a missing publisher names the catalogue plugin that would have to be enabled.
    """
    out: list[str] = []
    publisher: dict[str, str] = {}
    for entry in enabled:
        for name in _maps(entry, "writes"):
            if name in KERNEL_MAPS:
                out.append(f"plugin {entry.urn} publishes map {name!r}, which the kernel owns; only it writes it")
            elif publisher.setdefault(name, entry.urn) != entry.urn:
                out.append(f"map {name!r} has two publishers: {publisher[name]} and {entry.urn}")
    if not reads:
        return out
    for entry in enabled:
        for name in _maps(entry, "reads"):
            if name in KERNEL_MAPS or name in publisher:
                continue
            offers = sorted(c.urn for c in catalogue if name in _maps(c, "writes"))
            hint = f"; enable {' or '.join(offers)}" if offers else "; no installed plugin publishes it"
            out.append(f"plugin {entry.urn} reads map {name!r}, but no enabled plugin publishes it{hint}")
    return out
