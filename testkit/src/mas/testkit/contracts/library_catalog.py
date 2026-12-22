#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The library catalog conformance kit.

A library catalog says which apps, datasets and tools the manifest libraries hold and where each one is. The runtime
resolves ``library:name@version`` references through it and knows no folder layout, so it must answer for any id
(``None`` for one it does not know, never an exception), take the first library to name an id, give a bare name the
highest version, hand out listings the caller may change, and read the disk again after ``clear_cache``. It reads
files and nothing else.

The kit builds small libraries in a temporary folder (``apps/<name>/v1``, ``datasets/<name>.yaml``,
``tools/<name>/<name>.tool.yaml``) and asks the catalog over them. ``SUBJECT.over(roots)`` is a context manager that
yields a catalog reading exactly those roots. Run the kit in pytest::

    class TestMyCatalog(LibraryCatalogConformance):
        plugin_class = MyCatalog
"""

from __future__ import annotations

import contextlib
import importlib
import os
import socket
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

import jsonschema
from mas.testkit.contracts.base import Conformance, Kit, make_registry

INVARIANTS, invariant = make_registry()

GHOST = "kit-no-such-object-7f3a"


def library(root: Path, *, apps: dict[str, tuple[str, ...]] | None = None, datasets=(), tools=()) -> Path:
    """A library folder: ``apps`` maps a name to its versions, ``datasets`` and ``tools`` list names."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "library.yaml").write_text("kind: Library\nmetadata: {name: " + root.name + "}\n", encoding="utf-8")
    for name, versions in (apps or {}).items():
        for version in versions:
            (root / "apps" / name / version).mkdir(parents=True, exist_ok=True)
            (root / "apps" / name / version / "mas.yaml").write_text("kind: MAS\n", encoding="utf-8")
    for name in datasets:
        (root / "datasets").mkdir(exist_ok=True)
        (root / "datasets" / f"{name}.yaml").write_text("kind: Dataset\nitems: []\n", encoding="utf-8")
    for name in tools:
        (root / "tools" / name).mkdir(parents=True, exist_ok=True)
        (root / "tools" / name / f"{name}.tool.yaml").write_text("kind: Tool\n", encoding="utf-8")
    return root


@dataclass
class LibraryCatalogSubject:
    """``cls`` is the plugin class; ``over(roots)`` yields an instance that reads exactly those library roots."""

    cls: type
    name: str
    over: Callable[[list[Path]], contextlib.AbstractContextManager[Any]]

    def schema(self) -> dict[str, Any]:
        return dict(self.cls.PARAMS_SCHEMA)


@invariant("LC-01", "It declares a valid JSON Schema for an object and refuses a parameter it does not read.")
def _declares(s: LibraryCatalogSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    assert not jsonschema.Draft7Validator(schema).is_valid({"__nope__": 1}), "PARAMS_SCHEMA accepts a parameter"


@invariant(
    "LC-02", "resolve() answers a path or None for any id, an unknown one, an empty one, a path, and never raises."
)
def _total(s: LibraryCatalogSubject) -> None:
    with tempfile.TemporaryDirectory() as tmp, s.over([library(Path(tmp) / "a", apps={"x": ("v1",)})]) as cat:
        for object_id in (GHOST, "", " ", "a/b", "../x", "x@", "@v1", "x@v99", "é中", "x" * 5000):
            for kind in (None, "app", "dataset"):
                try:
                    found = cat.resolve(object_id, kind=kind)
                except Exception as exc:
                    raise AssertionError(
                        f"resolve({object_id!r}, kind={kind!r}) raised {type(exc).__name__}: {exc}"
                    ) from exc
                assert found is None or Path(found).exists(), (
                    f"resolve({object_id!r}) named {found}, which is not there"
                )
        assert cat.resolve("x@v1", kind="app") is not None, "an app that is there is unknown to it"


@invariant(
    "LC-03", "A bare name is the highest version, an explicit name@version is that one, and a slash is not an id."
)
def _versions(s: LibraryCatalogSubject) -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        s.over([library(Path(tmp) / "a", apps={"x": ("v1", "v2", "v10")})]) as cat,
    ):
        apps = cat.apps()
        assert apps["x@v1"].name == "v1" and apps["x@v10"].name == "v10", f"explicit versions: {sorted(apps)}"
        assert apps["x"] == apps["x@v10"] == cat.resolve("x", kind="app"), "a bare name is not the highest version"
        assert cat.resolve("x@v2", kind="app") == apps["x@v2"], "resolve and the listing disagree"
        assert cat.resolve("apps/x/v1") is None, "a path was taken for an id"


@invariant("LC-04", "The first library to name an id keeps it; a later one adds only what is new.")
def _first_wins(s: LibraryCatalogSubject) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        first = library(Path(tmp).resolve() / "first", apps={"x": ("v1",)}, datasets=("d",), tools=("t",))
        second = library(
            Path(tmp).resolve() / "second", apps={"x": ("v1",), "y": ("v1",)}, datasets=("d", "e"), tools=("t", "u")
        )
        with s.over([first, second]) as cat:
            assert first in cat.apps()["x@v1"].parents, "a later library took an id the first one had"
            assert first in cat.datasets()["d"].parents and first in cat.tools()["t"].parents
            assert second in cat.apps()["y@v1"].parents, "an id only the second library has is missing"
            assert {"e"} <= set(cat.datasets()) and {"u"} <= set(cat.tools())


@invariant("LC-05", "A listing is a copy: changing the one it gave does not change the next answer.")
def _copies(s: LibraryCatalogSubject) -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        s.over([library(Path(tmp) / "a", apps={"x": ("v1",)}, datasets=("d",), tools=("t",))]) as cat,
    ):
        for listing in ("apps", "datasets", "tools"):
            first = getattr(cat, listing)()
            keys = set(first)
            first.clear()
            first["intruder"] = Path("/nowhere")
            assert set(getattr(cat, listing)()) == keys, f"changing the answer of {listing}() changed the catalog"


@invariant("LC-06", "After clear_cache the next answer reads the disk again; every path it lists exists.")
def _fresh(s: LibraryCatalogSubject) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = library(Path(tmp) / "a", apps={"x": ("v1",)})
        with s.over([root]) as cat:
            assert "y@v1" not in cat.apps()
            library(root, apps={"y": ("v1",)})
            cat.clear_cache()
            assert "y@v1" in cat.apps(), "an app added to the disk is not seen after clear_cache"
            assert cat.resolve("y@v1", kind="app") is not None
            for listing in (cat.apps(), cat.datasets(), cat.tools()):
                assert all(Path(p).exists() for p in listing.values()), "it lists a path that is not there"


@invariant("LC-07", "It reads no environment variable and opens no connection.")
def _pure(s: LibraryCatalogSubject) -> None:
    def no_net(*args: Any, **kwargs: Any):
        raise AssertionError("it opened a network connection")

    with tempfile.TemporaryDirectory() as tmp:
        root = library(Path(tmp) / "a", apps={"x": ("v1",)}, datasets=("d",), tools=("t",))
        reads: list[str] = []
        real = os.environ.get

        def spy(key: str, *args: Any) -> Any:
            reads.append(key)
            return real(key, *args)

        with (
            mock.patch.object(socket, "create_connection", no_net),
            mock.patch.object(socket.socket, "connect", no_net),
        ):
            with (
                mock.patch.object(os.environ, "get", spy),
                mock.patch.object(os, "getenv", lambda k, d=None: spy(k, d)),
            ):
                with s.over([root]) as cat:
                    cat.apps(), cat.datasets(), cat.tools(), cat.resolve("x"), cat.tool_manifest("t")
        assert not [k for k in reads if k.startswith("MAS_")], f"it read the environment: {reads}"


class DictLibraryCatalog:
    """The fake: reads ``roots`` (a list of folders) with the layout the kit builds, no memo."""

    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, roots: list[Path] | None = None) -> None:
        self.roots = list(roots or [])

    @staticmethod
    def _version_key(name: str) -> int:
        return int(name[1:]) if name[1:].isdigit() else -1

    def apps_in(self, root: Path) -> dict[str, Path]:
        out: dict[str, Path] = {}
        for family in sorted((root / "apps").glob("*")):
            for version in sorted(family.glob("v*"), key=lambda p: self._version_key(p.name)):
                out[f"{family.name}@{version.name}"] = version.resolve()
        return out

    def datasets_in(self, root: Path) -> dict[str, Path]:
        return {p.stem: p.resolve() for p in sorted((root / "datasets").glob("*.yaml"))}

    def _with_latest(self, found: dict[str, Path]) -> dict[str, Path]:
        latest: dict[str, tuple[int, Path]] = {}
        for key, path in found.items():
            name, _, version = key.partition("@")
            if version and (name not in latest or self._version_key(version) > latest[name][0]):
                latest[name] = (self._version_key(version), path)
        return {**{n: p for n, (_, p) in latest.items()}, **found}

    def _merged(self, per_root: Callable[[Path], dict[str, Path]]) -> dict[str, Path]:
        out: dict[str, Path] = {}
        for root in self.roots:
            for key, path in self._with_latest(per_root(root)).items():
                out.setdefault(key, path)
        return out

    def apps(self) -> dict[str, Path]:
        return self._merged(self.apps_in)

    def datasets(self) -> dict[str, Path]:
        return self._merged(self.datasets_in)

    def tools(self) -> dict[str, Path]:
        return self._merged(
            lambda root: {p.name: p.resolve() for p in sorted((root / "tools").glob("*")) if any(p.glob("*.tool.yaml"))}
        )

    def resolve(self, object_id: str, *, kind=None, library=None, root=None) -> Path | None:
        if not object_id or "/" in object_id:
            return None
        roots = [root] if root is not None else list(self.roots)
        for each in roots:
            found: dict[str, Path] = {}
            if kind in (None, "app"):
                found.update(self._with_latest(self.apps_in(each)))
            if kind in (None, "dataset"):
                found.update({k: v for k, v in self._with_latest(self.datasets_in(each)).items() if k not in found})
            if object_id in found:
                return found[object_id]
        return None

    def app_manifest(self, app_root: Path) -> Path | None:
        return next((app_root / n for n in ("mas.yaml", "mas-bench.yaml") if (app_root / n).is_file()), None)

    def dataset_file(self, path: Path) -> Path | None:
        return next(iter(sorted(path.glob("*.yaml"))), None) if path.is_dir() else None

    def tool_manifest(self, name: str) -> Path | None:
        found = self.tools().get(name)
        return next(iter(sorted(found.glob("*.tool.yaml"))), None) if found else None

    def check_dataset(self, dataset_path: Path, app_root: Path) -> None:
        return None

    def clear_cache(self) -> None:
        return None


def fake_subject() -> LibraryCatalogSubject:
    @contextlib.contextmanager
    def over(roots: list[Path]) -> Iterator[Any]:
        yield DictLibraryCatalog(roots)

    return LibraryCatalogSubject(DictLibraryCatalog, "DictLibraryCatalog", over)


def subject_for(cls: type, plugin_name: str, params: dict) -> LibraryCatalogSubject:
    """The subject of a registered catalog: it finds the libraries through ``discover_library_roots`` of its module,
    which the kit swaps for the roots it built."""
    module = importlib.import_module(cls.__module__)

    @contextlib.contextmanager
    def over(roots: list[Path]) -> Iterator[Any]:
        catalog = cls(**params)
        with mock.patch.object(module, "discover_library_roots", lambda: list(roots)):
            catalog.clear_cache()
            yield catalog
            catalog.clear_cache()

    return LibraryCatalogSubject(cls, plugin_name, over)


KIT = Kit(INVARIANTS)
run_invariants = KIT.run


class LibraryCatalogConformance(Conformance):
    """Pytest mixin: subclass it, set ``plugin_class`` and ``over`` (how an instance is made to read given roots)."""

    kit = KIT

    plugin_class: type | None = None
    plugin_name: str | None = None

    def over(self, roots: list[Path]) -> contextlib.AbstractContextManager[Any]:
        @contextlib.contextmanager
        def make() -> Iterator[Any]:
            yield self.plugin_class(roots)

        return make()

    def _subject(self) -> LibraryCatalogSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return LibraryCatalogSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__, self.over)
