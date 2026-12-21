#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas.registry — unified object factory for MAS manifest libraries."""

from __future__ import annotations

import importlib.metadata
import logging
from pathlib import Path

from mas.runtime.contracts.library_catalog import new_library_catalog

logger = logging.getLogger(__name__)


class NotFoundError(KeyError):
    """Raised when a named object is not found in the registry."""


_CATALOG = {"app": "apps", "dataset": "datasets", "tool": "tools"}  # the listing of the library_catalog for each kind


def _ep_group(kind: str) -> str:
    return f"mas.{kind}s"


def _discover(kind: str) -> dict[str, Path]:
    """Merge library catalog with ``mas.<kind>s`` entry points (EPs win)."""
    result = getattr(new_library_catalog(), _CATALOG[kind])()
    for ep in importlib.metadata.entry_points(group=_ep_group(kind)):
        try:
            fn = ep.load()
            path = fn() if callable(fn) else Path(str(fn))
            if path.exists():
                result[ep.name] = path
        except Exception:
            logger.warning("Failed to load %s entry point %r; skipping.", kind, ep.name, exc_info=True)
    return result


def get(kind: str, name: str) -> Path:
    objects = _discover(kind)
    if name not in objects:
        available = ", ".join(sorted(objects)) or f"(no {kind}s found)"
        raise NotFoundError(f"{kind.capitalize()} '{name}' not found in registry. Available: {available}.")
    return objects[name]


def list_names(kind: str) -> list[str]:
    return sorted(_discover(kind))


def list_objects(kind: str) -> dict[str, Path]:
    """Return the full ``{name: path}`` mapping for *kind* in a single discovery pass.

    Prefer this over calling :func:`get` once per name from :func:`list_names`
    — each call to :func:`get`/:func:`list_names` independently re-walks the
    filesystem and re-parses every manifest of that kind (no caching, since
    library roots/env can change between calls), so building a full mapping
    via a per-name ``get()`` loop is O(N) full rescans instead of one.
    """
    return dict(_discover(kind))
