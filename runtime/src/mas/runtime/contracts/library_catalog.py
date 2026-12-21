#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``library_catalog``: which apps, datasets and tools the manifest libraries hold, and where each one is.

A catalog id is ``name`` (the highest version) or ``name@version``; a slash is a path, never an id. The runtime
resolves a ``library:name@version`` reference through this contract and knows no folder layout. ``resolve`` answers
the path or ``None`` (never raises for an id it does not know), the listings are copies the caller may change, and
``clear_cache`` makes the next answer read the disk again. A catalog reads files and nothing else: no network, no
environment variable.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Protocol, runtime_checkable

PLUGIN_TYPE = "library_catalog"

KINDS = ("app", "dataset")


class NoLibraryCatalog(LookupError):
    """No ``library_catalog`` plugin is installed."""


@runtime_checkable
class LibraryCatalog(Protocol):
    PARAMS_SCHEMA: ClassVar[dict]

    def apps(self) -> dict[str, Path]:
        """Every app of every library: id to directory (a bare name stands for its highest version)."""
        ...

    def datasets(self) -> dict[str, Path]:
        """Every dataset of every library: id to file."""
        ...

    def tools(self) -> dict[str, Path]:
        """Every tool of every library: name to directory."""
        ...

    def apps_in(self, root: Path) -> dict[str, Path]:
        """The apps of one library root, explicit versions only."""
        ...

    def datasets_in(self, root: Path) -> dict[str, Path]:
        """The datasets of one library root, with the bare name of each family."""
        ...

    def resolve(
        self,
        object_id: str,
        *,
        kind: str | None = None,
        library: str | None = None,
        root: Path | None = None,
    ) -> Path | None:
        """The path of an app (directory) or a dataset (file); ``kind`` limits the search (``app``, ``dataset``).

        Searched in the library named ``library``, in the library at ``root``, else in every library in order."""
        ...

    def app_manifest(self, app_root: Path) -> Path | None:
        """The ``mas.yaml`` (or ``mas-bench.yaml``) of an app directory."""
        ...

    def dataset_file(self, path: Path) -> Path | None:
        """The dataset document inside a directory, or ``None``."""
        ...

    def tool_manifest(self, name: str) -> Path | None:
        """The ``*.tool.yaml`` that declares the tool *name*, across the libraries."""
        ...

    def check_dataset(self, dataset_path: Path, app_root: Path) -> None:
        """Warn when an app-specific dataset does not name this app."""
        ...

    def clear_cache(self) -> None: ...


def new_library_catalog() -> LibraryCatalog:
    """The default ``library_catalog`` plugin of the registry."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    name = registry.default_for(PLUGIN_TYPE)
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        raise NoLibraryCatalog(
            f"no {PLUGIN_TYPE} plugin is installed (default {name!r}); install a library that ships one"
        )
    return variant.load_class()()
