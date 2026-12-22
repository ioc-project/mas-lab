#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the runtime reads of a manifest library: its ``library.yaml``, the plugin manifests it declares and the
grammar of catalog ids (``library:name@version``).

Which apps, datasets and tools a library holds is the ``library_catalog`` plugin's business
(``mas.runtime.contracts.library_catalog``): the runtime asks it and names no folder layout. The model files a library
ships are read by ``lib.llm.library_models`` of library-standard.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

from mas.library_roots import discover_library_roots
from mas.runtime.constants import LIBRARY_MANIFEST_FILENAME
from mas.runtime.spec.source import load_yaml_file
from mas.version_spec import split_library_prefix, split_name_version

logger = logging.getLogger(__name__)


@lru_cache(maxsize=None)
def load_library_manifest(root: Path) -> dict[str, Any]:
    manifest_path = root / LIBRARY_MANIFEST_FILENAME
    if not manifest_path.is_file():
        # A genuinely absent library.yaml is a valid, optional case.
        return {}
    # A present-but-malformed library.yaml is a real configuration error, not
    # an optional-missing file: fail loud so a half-saved / broken manifest
    # surfaces immediately at discovery time. Swallowing it here silently
    # registers *zero* plugins for the library, which only shows up far
    # downstream as a confusing "no plugin registered for ..." error (this is
    # exactly how a corrupt library.yaml stayed hidden through a whole commit).
    try:
        data = load_yaml_file(manifest_path)
    except Exception as exc:
        raise ValueError(f"Failed to parse library manifest {manifest_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Library manifest {manifest_path} must be a mapping, got {type(data).__name__}.")
    return data


def resolve_manifest_entry(root: Path, rel: str) -> Path | None:
    if not isinstance(rel, str) or not rel.strip():
        return None
    candidate = (root / rel.strip()).resolve()
    return candidate if candidate.exists() else None


def parse_library_ref(ref: str) -> tuple[str, str] | None:
    """Split ``library:object`` when *ref* is that form (not a filesystem path)."""
    scheme, object_id = split_library_prefix(ref)
    if scheme is None:
        return None
    return scheme, object_id


def parse_versioned_id(object_id: str) -> tuple[str, str | None]:
    """Split ``name@version``. Bare ``name`` means latest (``version is None``).

    Same separator as plugin ids (``react@v1``). Folder ``v2`` maps to ``@v2``.
    """
    return split_name_version(object_id)


def versioned_id(name: str, version: str | None) -> str:
    """Format ``name`` or ``name@version``."""
    if not version:
        return name
    ver = version if str(version).startswith("v") else f"v{version}"
    return f"{name}@{ver}"


def lookup_versioned(index: dict[str, Path], object_id: str) -> Path | None:
    if object_id in index:
        return index[object_id]
    name, ver = parse_versioned_id(object_id)
    if not name:
        return None
    if ver:
        return index.get(versioned_id(name, ver))
    return index.get(name)


def _declares_plugins(manifest: dict[str, Any]) -> bool:
    """True when ``library.yaml`` declares plugin-manifest content directly.

    Signalled by the presence of the ``types:`` and/or ``plugins:`` keys
    (``plugins:`` here is always a *list* of plugin declarations, see
    :mod:`mas.runtime.registry.bootstrap`). This check is a key-presence
    test, not a shape guess: the name->path split-file catalog below uses
    a differently-named key (``plugin_manifests:``) precisely so the two
    conventions never need to be disambiguated by inspecting value types.
    """
    return bool(manifest.get("types")) or bool(manifest.get("plugins"))


def _discover_plugin_manifests_from_catalog(root: Path, manifest: dict[str, Any]) -> list[Path]:
    """Explicit ``plugin_manifests:`` catalog in ``library.yaml`` (name -> relative path).

    Only used when a library wants to split its plugin declarations across
    multiple files; most libraries should just declare ``types:``/``plugins:``
    directly in ``library.yaml`` (see :func:`_declares_plugins`).
    """
    found: list[Path] = []
    catalog = manifest.get("plugin_manifests")
    if not isinstance(catalog, dict):
        return found
    for name, rel in catalog.items():
        if not isinstance(name, str):
            continue
        path = resolve_manifest_entry(root, rel)
        if path is not None and path.is_file():
            found.append(path)
    return found


def _discover_plugin_manifests_from_scan(root: Path) -> list[Path]:
    """Convention fallback: any ``*.plugins.yaml`` under ``<root>/plugins/``.

    Same rationale as :func:`_discover_plugin_manifests_from_catalog` — an
    escape hatch for libraries that split plugin declarations across
    multiple files, not the primary mechanism.
    """
    found: list[Path] = []
    plugins_dir = root / "plugins"
    if not plugins_dir.is_dir():
        return found
    for path in sorted(plugins_dir.rglob("*.plugins.yaml")):
        found.append(path.resolve())
    return found


def discover_plugin_manifests() -> list[Path]:
    """Resolve plugin manifests (generic ``types:``/``plugins:`` YAML, see
    :mod:`mas.runtime.registry.bootstrap`) from every known library root.

    ``library.yaml`` *is* the plugin manifest: it doubles as library
    metadata (``kind: Library`` — name/description/version/module_base,
    read by the ``library_catalog`` plugin for apps, datasets and tools) and, when it declares ``types:``/``plugins:``
    directly, as the manifest fed straight into ``register_manifest_data``.
    A library only needs a separate ``*.plugins.yaml`` file if it genuinely
    wants to split its plugin declarations across multiple files, via
    either:

    1. An explicit ``plugin_manifests:`` catalog in ``library.yaml`` (name -> relative path).
    2. A scan fallback: any ``<root>/plugins/*.plugins.yaml``.

    All three are additive per root; duplicates across roots are not
    deduplicated here — :func:`~mas.runtime.registry.bootstrap.load_registry`
    registers each file exactly once per process since it iterates this list
    directly.
    """
    found: list[Path] = []
    seen: set[Path] = set()
    for root in discover_library_roots():
        manifest = load_library_manifest(root)
        candidates: list[Path] = []
        if _declares_plugins(manifest):
            candidates.append((root / LIBRARY_MANIFEST_FILENAME).resolve())
        candidates.extend(_discover_plugin_manifests_from_catalog(root, manifest))
        candidates.extend(_discover_plugin_manifests_from_scan(root))
        for path in candidates:
            if path not in seen:
                seen.add(path)
                found.append(path)
    return found


def clear_catalog_discovery_cache() -> None:
    """Drop the memoized ``library.yaml`` parses and, when a ``library_catalog`` plugin is installed, its indices.

    Call this after a library's on-disk contents change (a temp library directory rewritten mid-test) so the next
    resolution re-reads them.
    """
    from mas.runtime.contracts.library_catalog import NoLibraryCatalog, new_library_catalog

    load_library_manifest.cache_clear()
    try:
        new_library_catalog().clear_cache()
    except NoLibraryCatalog:
        pass
