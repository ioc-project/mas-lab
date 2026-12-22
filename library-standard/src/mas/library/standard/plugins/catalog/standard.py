#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The standard ``library_catalog``: apps, datasets and tools found by reading the manifest libraries on disk.

Ids are ``name`` (the highest version) or ``name@version``; a slash is a path, never an id. Apps come from the
``apps:`` of ``library.yaml``, then a scan of ``apps/<name>/v*``; datasets and tools in the same way. Libraries are
read in the order ``mas.library_roots`` finds them and the first one to name an id keeps it. The reads are memoized
by library root: ``clear_cache`` drops them.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar

from mas.library_catalog import (
    load_library_manifest,
    lookup_versioned,
    parse_versioned_id,
    resolve_manifest_entry,
    versioned_id,
)
from mas.library_roots import discover_library_roots, resolve_named_library_root
from mas.runtime.spec.source import load_yaml_file
from mas.version_spec import app_satisfies, parse_app_dependency, version_sort_key

logger = logging.getLogger(__name__)


def _is_app_directory(path: Path) -> bool:
    """True when *path* is a MAS app root (``mas.yaml`` or standalone agent layout)."""
    if (path / "mas.yaml").is_file() or (path / "mas-bench.yaml").is_file():
        return True
    if (path / "agent.yaml").is_file():
        return True
    agents_dir = path / "agents"
    if not agents_dir.is_dir():
        return False
    if any(agents_dir.glob("*.yaml")):
        return True
    return any(agents_dir.glob("*/AGENT.md"))


def _dataset_keys(path: Path, datasets_dir: Path) -> list[str]:
    keys: list[str] = []
    try:
        data = load_yaml_file(path)
    except Exception:
        logger.warning("Failed to parse dataset manifest %s; ignoring.", path, exc_info=True)
        data = {}

    meta_name = (data.get("metadata") or {}).get("name") or data.get("name")
    if isinstance(meta_name, str) and meta_name.strip():
        keys.append(meta_name.strip())

    rel = path.relative_to(datasets_dir)
    if rel.parent != Path("."):
        keys.append(f"{rel.parent.name}-{path.stem}")
    keys.append(path.stem)
    return keys


def _version_named_dirs(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return [child for child in sorted(path.iterdir()) if child.is_dir() and child.name.startswith("v")]


def _version_dirs(path: Path) -> list[Path]:
    return [child for child in _version_named_dirs(path) if _is_app_directory(child)]


def _register_catalog_entry(found: dict[str, Path], name: str, path: Path, version: str | None) -> None:
    resolved = path.resolve()
    if version:
        found[versioned_id(name, version)] = resolved
    else:
        found.setdefault(name, resolved)


def _add_latest_aliases(found: dict[str, Path]) -> dict[str, Path]:
    """Bare ``name`` resolves to the highest ``name@version`` when versions exist."""
    by_name: dict[str, dict[str, Path]] = {}
    for key, path in found.items():
        name, ver = parse_versioned_id(key)
        if name and ver:
            by_name.setdefault(name, {})[ver] = path
    aliased = dict(found)
    for name, versions in by_name.items():
        latest = max(versions, key=version_sort_key)
        aliased.setdefault(name, versions[latest])
    return aliased


def _discover_apps_from_manifest(root: Path, manifest: dict[str, Any]) -> dict[str, Path]:
    """Index ``library.yaml`` ``apps:`` entries.

    A catalog key may be a family (``trip-planner: apps/trip-planner``) whose
    children are ``v*`` version folders, or an explicit version
    (``trip-planner@v2: apps/trip-planner/v2``).
    """
    found: dict[str, Path] = {}
    apps = manifest.get("apps")
    if not isinstance(apps, dict):
        return found

    for name, rel in apps.items():
        if not isinstance(name, str):
            continue
        path = resolve_manifest_entry(root, rel)
        if path is None or not path.is_dir():
            continue
        key_name, key_ver = parse_versioned_id(name)
        versions = _version_dirs(path)
        if versions and not _is_app_directory(path):
            family = key_name or path.name
            for ver_dir in versions:
                _register_catalog_entry(found, family, ver_dir, ver_dir.name)
            continue
        if _is_app_directory(path):
            family = key_name or path.name
            version = key_ver
            if version is None and path.name.startswith("v") and path.parent.name == family:
                version = path.name
            _register_catalog_entry(found, family, path, version)
    return found


def _discover_apps_from_scan(root: Path) -> dict[str, Path]:
    """Scan ``apps/<name>/v*`` → ``name@version``. Bare ``apps/<name>`` stays ``name``."""
    found: dict[str, Path] = {}
    apps_dir = root / "apps"
    if not apps_dir.is_dir():
        return found
    for app_dir in sorted(apps_dir.iterdir()):
        if not app_dir.is_dir():
            continue
        if _is_app_directory(app_dir):
            _register_catalog_entry(found, app_dir.name, app_dir, None)
            continue
        for ver_dir in _version_dirs(app_dir):
            _register_catalog_entry(found, app_dir.name, ver_dir, ver_dir.name)
    return found


@lru_cache(maxsize=None)
def apps_in_library(root: Path) -> dict[str, Path]:
    """Catalog ids → app directories for one library root (explicit versions only)."""
    manifest = load_library_manifest(root)
    found = _discover_apps_from_manifest(root, manifest)
    for name, path in _discover_apps_from_scan(root).items():
        found.setdefault(name, path)
    return found


def discover_apps() -> dict[str, Path]:
    """Resolve apps from ``library.yaml`` first, then ``apps/<name>/v*`` scan.

    Bare ``name`` aliases the highest ``name@version``. Later library roots
    do not overwrite an earlier id.
    """
    found: dict[str, Path] = {}
    for root in discover_library_roots():
        for name, path in _add_latest_aliases(apps_in_library(root)).items():
            found.setdefault(name, path)
    return found


@lru_cache(maxsize=None)
def _index_apps(root: Path) -> dict[str, Path]:
    return _add_latest_aliases(apps_in_library(root))


@lru_cache(maxsize=None)
def index_datasets(root: Path) -> dict[str, Path]:
    manifest = load_library_manifest(root)
    found = _discover_datasets_from_manifest(root, manifest)
    for name, path in _discover_datasets_from_scan(root).items():
        found.setdefault(name, path)
    return _add_latest_aliases(found)


def resolve_id_in_library(
    root: Path,
    object_id: str,
    *,
    kind: str | None = None,
) -> Path | None:
    """Resolve a catalog id inside one library root.

    *kind* is ``app`` (directory), ``dataset`` (file), or ``None`` (app, then
    dataset). Ids use ``name`` (latest) or ``name@version``. Slash is a path,
    not an id alias.
    """
    if kind in (None, "app"):
        path = lookup_versioned(_index_apps(root), object_id)
        if path is not None:
            return path
    if kind in (None, "dataset"):
        path = lookup_versioned(index_datasets(root), object_id)
        if path is not None:
            return path
    return None


def resolve_catalog_id(
    object_id: str,
    *,
    kind: str | None = None,
    library: str | None = None,
) -> Path | None:
    """Resolve ``name`` / ``name@version`` across libraries, or in one named library."""
    if library:
        root = resolve_named_library_root(library)
        if root is None:
            return None
        return resolve_id_in_library(root, object_id, kind=kind)
    for root in discover_library_roots():
        path = resolve_id_in_library(root, object_id, kind=kind)
        if path is not None:
            return path
    return None


def resolve_library_app(scheme: str, app_id: str) -> Path | None:
    """Resolve ``scheme:app_id`` to an application directory."""
    root = resolve_named_library_root(scheme)
    if root is None:
        return None
    return resolve_id_in_library(root, app_id, kind="app")


def app_manifest_file(app_root: Path) -> Path | None:
    """Return ``mas.yaml`` / ``mas-bench.yaml`` under an app directory."""
    for name in ("mas.yaml", "mas-bench.yaml"):
        candidate = app_root / name
        if candidate.is_file():
            return candidate
    return None


def _looks_like_dataset(path: Path) -> bool:
    """True for ``kind: Dataset`` (or a legacy untyped dataset YAML)."""
    try:
        data = load_yaml_file(path)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    kind = data.get("kind")
    if kind == "Dataset":
        return True
    if kind:
        return False
    spec = data.get("spec")
    return isinstance(data.get("items"), list) or (isinstance(spec, dict) and isinstance(spec.get("items"), list))


def dataset_file_in_dir(path: Path) -> Path | None:
    if not path.is_dir():
        return None
    preferred = path / "dataset.yaml"
    if preferred.is_file() and _looks_like_dataset(preferred):
        return preferred.resolve()
    matches = [candidate.resolve() for candidate in sorted(path.glob("*.yaml")) if _looks_like_dataset(candidate)]
    if not matches:
        return None
    return matches[0]


def _index_dataset_family(found: dict[str, Path], name: str, path: Path, key_ver: str | None) -> None:
    versions = [child for child in _version_named_dirs(path) if dataset_file_in_dir(child) is not None]
    if versions:
        family = name or path.name
        for ver_dir in versions:
            dataset = dataset_file_in_dir(ver_dir)
            if dataset is not None:
                _register_catalog_entry(found, family, dataset, ver_dir.name)
        return
    dataset = path if path.is_file() else dataset_file_in_dir(path)
    if dataset is not None:
        _register_catalog_entry(found, name or path.stem, dataset, key_ver)


def _discover_datasets_from_manifest(root: Path, manifest: dict[str, Any]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    datasets = manifest.get("datasets")
    if not isinstance(datasets, dict):
        return found

    for name, rel in datasets.items():
        if not isinstance(name, str):
            continue
        path = resolve_manifest_entry(root, rel)
        if path is None:
            continue
        key_name, key_ver = parse_versioned_id(name)
        family = key_name or name
        if path.is_file():
            _register_catalog_entry(found, family, path, key_ver)
            if key_ver:
                found.setdefault(name, path.resolve())
            continue
        _index_dataset_family(found, family, path, key_ver)
    return found


def _scan_generic_datasets(root: Path, found: dict[str, Path]) -> None:
    datasets_dir = root / "datasets"
    if not datasets_dir.is_dir():
        return
    for path in sorted(datasets_dir.rglob("*.yaml")):
        if not _looks_like_dataset(path):
            continue
        resolved = path.resolve()
        for key in _dataset_keys(path, datasets_dir):
            found.setdefault(key, resolved)


def _family_name_from_dataset_dir(path: Path) -> str:
    dataset = dataset_file_in_dir(path)
    if dataset is None:
        return path.name
    try:
        data = load_yaml_file(dataset)
    except Exception:
        return path.name
    if not isinstance(data, dict):
        return path.name
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return path.name


def _scan_one_datasets_dir(datasets_dir: Path, found: dict[str, Path], default_version: str | None) -> None:
    if not datasets_dir.is_dir():
        return
    for child in sorted(datasets_dir.iterdir()):
        if child.suffix in {".yaml", ".yml"} and child.is_file() and _looks_like_dataset(child):
            _register_catalog_entry(found, child.stem, child, default_version)
            continue
        if not child.is_dir():
            continue
        _index_dataset_family(found, _family_name_from_dataset_dir(child), child, default_version)


def _scan_app_datasets(root: Path, found: dict[str, Path]) -> None:
    """App-specific datasets live at ``apps/<app>/v<N>/datasets/<name>/``.

    Genuinely unversioned apps (no ``v*`` folders at all) keep scanning
    ``apps/<app>/datasets/<name>/`` instead — unchanged from before. For an
    app that does have its own ``v*`` version folders, only the version
    folders are scanned: the family-level ``apps/<app>/datasets/`` fallback
    no longer also runs for it, so the older sibling layout
    ``apps/<app>/datasets/<name>/v<N>/`` no longer indexes for a versioned
    app (it was always redundant there, since the same dataset already
    indexes under its ``v<N>/datasets/<name>/`` location).
    """
    apps_dir = root / "apps"
    if not apps_dir.is_dir():
        return
    for app_dir in sorted(apps_dir.iterdir()):
        if not app_dir.is_dir():
            continue
        version_dirs = _version_named_dirs(app_dir)
        for ver_dir in version_dirs:
            _scan_one_datasets_dir(ver_dir / "datasets", found, ver_dir.name)
        if not version_dirs:
            _scan_one_datasets_dir(app_dir / "datasets", found, None)


def _discover_datasets_from_scan(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    _scan_generic_datasets(root, found)
    _scan_app_datasets(root, found)
    return found


def discover_datasets() -> dict[str, Path]:
    """Resolve datasets from ``library.yaml``, then generic ``datasets/`` and app version folders."""
    found: dict[str, Path] = {}
    for root in discover_library_roots():
        for name, path in index_datasets(root).items():
            found.setdefault(name, path)
    return found


def catalog_id_for_app_root(app_root: Path) -> str:
    """``trip-planner@v2`` for ``apps/trip-planner/v2``, else the directory name."""
    if app_root.name.startswith("v"):
        return versioned_id(app_root.parent.name, app_root.name)
    return app_root.name


def ensure_dataset_supports_app(dataset_path: Path, app_root: Path) -> None:
    """Raise ``ValueError`` when an app-specific dataset does not declare this app."""
    try:
        data = load_yaml_file(dataset_path)
    except Exception:
        return
    if not isinstance(data, dict):
        return
    spec = data.get("spec") if isinstance(data.get("spec"), dict) else {}
    raw = spec.get("app")
    if raw is None:
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        raw = meta.get("app")
    if raw is None:
        return
    app_id = catalog_id_for_app_root(app_root)
    dep = parse_app_dependency(raw)
    if dep is None:
        return
    if app_satisfies(app_id, dep):
        return
    logger.warning(
        "Dataset %s declares spec.app: %s, which does not include app %s; loading anyway",
        dataset_path,
        dep,
        app_id,
    )


def _discover_tools_from_manifest(root: Path, manifest: dict[str, Any]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    tools = manifest.get("tools")
    if not isinstance(tools, dict):
        return found

    for name, rel in tools.items():
        if not isinstance(name, str):
            continue
        path = resolve_manifest_entry(root, rel)
        if path is not None and path.is_dir() and any(path.glob("*.tool.yaml")):
            found[name] = path
    return found


def _discover_tools_from_scan(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    tools_dir = root / "tools"
    if not tools_dir.is_dir():
        return found
    for tool_dir in sorted(tools_dir.iterdir()):
        if tool_dir.is_dir() and any(tool_dir.glob("*.tool.yaml")):
            found[tool_dir.name] = tool_dir.resolve()
    return found


def discover_tools() -> dict[str, Path]:
    """Resolve tools from ``library.yaml`` first, then ``tools/<name>/*.tool.yaml`` scan."""
    found: dict[str, Path] = {}
    for root in discover_library_roots():
        manifest = load_library_manifest(root)
        for name, path in _discover_tools_from_manifest(root, manifest).items():
            found[name] = path
        for name, path in _discover_tools_from_scan(root).items():
            found.setdefault(name, path)
    return found


def _tool_manifest_in_dir(path: Path) -> Path | None:
    """Return a ``*.tool.yaml`` file for *path* (the file itself, or one inside a dir)."""
    if path.is_file() and path.name.endswith(".tool.yaml"):
        return path.resolve()
    if path.is_dir():
        matches = sorted(path.glob("*.tool.yaml"))
        if matches:
            return matches[0].resolve()
    return None


def find_tool_manifest(name: str) -> Path | None:
    """Resolve a bare tool *name* to its ``*.tool.yaml`` file across library roots.

    This is the tool-name → implementation catalog: a name written in
    ``spec.tools`` (from YAML or a ``--tool`` CLI flag) is mapped to the tool
    manifest that declares its implementation. Resolution order per library
    root: the ``library.yaml`` ``tools:`` map, then a flat
    ``tools/<name>.tool.yaml``, then ``tools/<name>/*.tool.yaml``. Returns
    ``None`` when no library declares the name.
    """
    if not name or not isinstance(name, str):
        return None
    for root in discover_library_roots():
        manifest = load_library_manifest(root)
        tools = manifest.get("tools")
        if isinstance(tools, dict):
            rel = tools.get(name)
            if isinstance(rel, str) and rel.strip():
                entry = resolve_manifest_entry(root, rel)
                if entry is not None and (found := _tool_manifest_in_dir(entry)) is not None:
                    return found
        for candidate in (root / "tools" / f"{name}.tool.yaml", root / "tools" / name):
            if candidate.exists() and (found := _tool_manifest_in_dir(candidate)) is not None:
                return found
    return None


class StandardLibraryCatalog:
    """The ``library_catalog`` plugin over the functions above."""

    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {"type": "object", "additionalProperties": False, "properties": {}}

    def apps(self) -> dict[str, Path]:
        return discover_apps()

    def datasets(self) -> dict[str, Path]:
        return discover_datasets()

    def tools(self) -> dict[str, Path]:
        return discover_tools()

    def apps_in(self, root: Path) -> dict[str, Path]:
        return apps_in_library(root)

    def datasets_in(self, root: Path) -> dict[str, Path]:
        return index_datasets(root)

    def resolve(
        self,
        object_id: str,
        *,
        kind: str | None = None,
        library: str | None = None,
        root: Path | None = None,
    ) -> Path | None:
        if root is not None:
            return resolve_id_in_library(root, object_id, kind=kind)
        return resolve_catalog_id(object_id, kind=kind, library=library)

    def app_manifest(self, app_root: Path) -> Path | None:
        return app_manifest_file(app_root)

    def dataset_file(self, path: Path) -> Path | None:
        return dataset_file_in_dir(path)

    def tool_manifest(self, name: str) -> Path | None:
        return find_tool_manifest(name)

    def check_dataset(self, dataset_path: Path, app_root: Path) -> None:
        ensure_dataset_supports_app(dataset_path, app_root)

    def clear_cache(self) -> None:
        apps_in_library.cache_clear()
        _index_apps.cache_clear()
        index_datasets.cache_clear()
