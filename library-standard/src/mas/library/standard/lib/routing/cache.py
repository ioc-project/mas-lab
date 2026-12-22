#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the workspace keeps what discovery learned, so the next run starts warm.

The cache is an ``object_store`` of the workspace: blobs ``<sha256>.blob`` under ``<root>/blobs`` and references
``refs/<name>.ref`` (a ``/`` of a name is written ``%``) holding a key. The provider directory keeps one reference,
``provider_directory/latest``, so a workspace holds at most the snapshots of the last scans.

It is off unless the spec turns it on (no environment variable does). ``cache: true`` puts it in the workspace
(``.mas/cache/routing`` beside the nearest ``config.yaml``, else under the working directory); ``cache: <path>`` names
a folder (relative to the workspace); ``store: {type, params}`` binds any object store instead and wins over ``cache``.
Deleting the folder is the whole cleanup: the next scan makes it again, and a run never fails for a missing cache.
"""

from __future__ import annotations

from pathlib import Path

from mas.runtime.contracts.object_store import ObjectStoreContract, new_object_store
from mas.runtime.workspace_config import find_project_root

DEFAULT_CACHE_DIR = ".mas/cache/routing"


def cache_path(cache: bool | str | None, *, base: Path | None = None) -> Path | None:
    """The folder ``cache`` names, or ``None`` when the cache is off (``False``, ``None`` or empty)."""
    if not cache:
        return None
    root = base if base is not None else (find_project_root() or Path.cwd())
    raw = DEFAULT_CACHE_DIR if cache is True else str(cache)
    path = Path(raw).expanduser()
    return path if path.is_absolute() else root / path


def cache_store(cache: bool | str | None, *, base: Path | None = None) -> ObjectStoreContract | None:
    """The object store of the workspace cache, or ``None`` when it is off."""
    path = cache_path(cache, base=base)
    if path is None:
        return None
    return new_object_store({"type": "filesystem", "params": {"path": str(path)}})
