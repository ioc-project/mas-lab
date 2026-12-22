#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The standard catalog indexes versioned apps, datasets and tools from a library root on disk."""

from __future__ import annotations

import logging
from pathlib import Path

import mas.library.standard.plugins.catalog.standard as cat
import pytest

DATASET = "kind: Dataset\nspec:\n  items: []\n"


@pytest.fixture(autouse=True)
def _fresh():
    cat.StandardLibraryCatalog().clear_cache()
    yield
    cat.StandardLibraryCatalog().clear_cache()


def _app(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "mas.yaml").write_text("x", encoding="utf-8")
    return path


def _lib(tmp_path: Path, manifest: str = "name: x\n") -> Path:
    root = tmp_path / "lib"
    root.mkdir()
    (root / "library.yaml").write_text(manifest, encoding="utf-8")
    return root


def test_versioned_apps_get_a_latest_alias_from_scan(tmp_path: Path):
    root = _lib(tmp_path)
    _app(root / "apps" / "trip" / "v1")
    v2 = _app(root / "apps" / "trip" / "v2")
    flat = _app(root / "apps" / "solo")
    apps = cat.apps_in_library(root)
    assert apps["trip@v2"] == v2.resolve()
    assert apps["solo"] == flat.resolve()
    aliased = cat._add_latest_aliases(apps)
    assert aliased["trip"] == v2.resolve()
    assert cat.resolve_id_in_library(root, "trip", kind="app") == v2.resolve()
    assert cat.resolve_id_in_library(root, "trip@v1", kind="app") == (root / "apps/trip/v1").resolve()
    assert cat.resolve_id_in_library(root, "ghost") is None


def test_manifest_family_expands_version_folders_and_plain_app(tmp_path: Path):
    root = _lib(tmp_path, "apps:\n  trip: apps/trip\n  one@v3: apps/one/v3\n  plain: apps/plain\n  gone: nowhere\n")
    _app(root / "apps" / "trip" / "v1")
    _app(root / "apps" / "trip" / "v2")
    _app(root / "apps" / "one" / "v3")
    plain = _app(root / "apps" / "plain")
    apps = cat.apps_in_library(root)
    assert {"trip@v1", "trip@v2", "one@v3", "plain"} <= set(apps)
    assert apps["plain"] == plain.resolve()
    assert "gone" not in apps


def test_manifest_version_dir_named_after_family_infers_version(tmp_path: Path):
    root = _lib(tmp_path, "apps:\n  trip: apps/trip/v7\n")
    v7 = _app(root / "apps" / "trip" / "v7")
    assert cat.apps_in_library(root)["trip@v7"] == v7.resolve()


def test_app_manifest_file_prefers_mas_yaml(tmp_path: Path):
    app = tmp_path / "a"
    app.mkdir()
    assert cat.app_manifest_file(app) is None
    (app / "mas-bench.yaml").write_text("x", encoding="utf-8")
    assert cat.app_manifest_file(app) == app / "mas-bench.yaml"
    (app / "mas.yaml").write_text("x", encoding="utf-8")
    assert cat.app_manifest_file(app) == app / "mas.yaml"


def test_dataset_file_in_dir_prefers_dataset_yaml(tmp_path: Path):
    d = tmp_path / "d"
    d.mkdir()
    assert cat.dataset_file_in_dir(tmp_path / "missing") is None
    assert cat.dataset_file_in_dir(d) is None
    (d / "other.yaml").write_text("name: notdata\n", encoding="utf-8")
    assert cat.dataset_file_in_dir(d) is None
    (d / "b.yaml").write_text(DATASET, encoding="utf-8")
    assert cat.dataset_file_in_dir(d) == (d / "b.yaml").resolve()
    (d / "dataset.yaml").write_text(DATASET, encoding="utf-8")
    assert cat.dataset_file_in_dir(d) == (d / "dataset.yaml").resolve()


def test_looks_like_dataset_rejects_non_dicts_other_kinds_and_bad_yaml(tmp_path: Path):
    lst = tmp_path / "l.yaml"
    lst.write_text("- a\n", encoding="utf-8")
    other = tmp_path / "o.yaml"
    other.write_text("kind: Tool\nitems: []\n", encoding="utf-8")
    bad = tmp_path / "b.yaml"
    bad.write_text("::: [", encoding="utf-8")
    assert not cat._looks_like_dataset(lst)
    assert not cat._looks_like_dataset(other)
    assert not cat._looks_like_dataset(bad)


def test_datasets_from_manifest_file_family_and_versioned_key(tmp_path: Path):
    root = _lib(
        tmp_path,
        "datasets:\n  solo: data/solo.yaml\n  pinned@v2: data/pinned.yaml\n  fam: data/fam\n"
        "  none: data/none\n  zzz: missing\n",
    )
    (root / "data" / "fam" / "v1").mkdir(parents=True)
    (root / "data" / "fam" / "v2").mkdir(parents=True)
    (root / "data" / "none").mkdir()
    (root / "data" / "solo.yaml").write_text(DATASET, encoding="utf-8")
    (root / "data" / "pinned.yaml").write_text(DATASET, encoding="utf-8")
    (root / "data" / "fam" / "v1" / "dataset.yaml").write_text(DATASET, encoding="utf-8")
    (root / "data" / "fam" / "v2" / "dataset.yaml").write_text(DATASET, encoding="utf-8")
    ds = cat.index_datasets(root)
    assert ds["solo"] == (root / "data/solo.yaml").resolve()
    assert ds["pinned@v2"] == (root / "data/pinned.yaml").resolve()
    assert ds["fam@v2"] == (root / "data/fam/v2/dataset.yaml").resolve()
    assert ds["fam"] == ds["fam@v2"]
    assert "none" not in ds and "zzz" not in ds


def test_datasets_from_manifest_unversioned_directory(tmp_path: Path):
    root = _lib(tmp_path, "datasets:\n  plain: data/plain\n")
    (root / "data" / "plain").mkdir(parents=True)
    (root / "data" / "plain" / "x.yaml").write_text(DATASET, encoding="utf-8")
    assert cat.index_datasets(root)["plain"] == (root / "data/plain/x.yaml").resolve()


def test_generic_and_app_dataset_scans(tmp_path: Path):
    root = _lib(tmp_path)
    gen = root / "datasets" / "grp"
    gen.mkdir(parents=True)
    (gen / "thing.yaml").write_text("kind: Dataset\nmetadata:\n  name: named\nspec:\n  items: []\n", encoding="utf-8")
    (gen / "notds.yaml").write_text("name: x\n", encoding="utf-8")
    ver = root / "apps" / "app" / "v1" / "datasets"
    (ver / "inner").mkdir(parents=True)
    (ver / "inner" / "dataset.yaml").write_text(DATASET, encoding="utf-8")
    (ver / "loose.yml").write_text(DATASET, encoding="utf-8")
    (ver / "readme.txt").write_text("hi", encoding="utf-8")
    (root / "apps" / "file.txt").write_text("x", encoding="utf-8")
    unv = root / "apps" / "unv" / "datasets" / "set"
    unv.mkdir(parents=True)
    (unv / "dataset.yaml").write_text("kind: Dataset\nmetadata:\n  name: fancy\nspec:\n  items: []\n", encoding="utf-8")
    broken = root / "apps" / "unv" / "datasets" / "brk"
    broken.mkdir()
    (broken / "dataset.yaml").write_text(DATASET, encoding="utf-8")
    ds = cat.index_datasets(root)
    assert ds["named"] == ds["grp-thing"] == ds["thing"]
    assert "notds" not in ds
    assert "inner@v1" in ds
    assert "loose@v1" in ds
    assert "fancy" in ds
    assert cat._family_name_from_dataset_dir(tmp_path / "nope") == "nope"
    assert cat._family_name_from_dataset_dir(broken) == "brk"
    assert cat._family_name_from_dataset_dir(unv) == "fancy"


def test_family_name_falls_back_when_yaml_is_not_a_mapping(tmp_path: Path):
    d = tmp_path / "fam"
    d.mkdir()
    (d / "dataset.yaml").write_text("items: []\n", encoding="utf-8")
    assert cat._family_name_from_dataset_dir(d) == "fam"
    (d / "dataset.yaml").write_text("items: []\nmetadata: {name: '  '}\n", encoding="utf-8")
    assert cat._family_name_from_dataset_dir(d) == "fam"


def test_resolve_catalog_id_across_roots_and_named_library(tmp_path: Path, monkeypatch):
    first_parent = tmp_path / "a"
    first_parent.mkdir()
    first = _lib(first_parent)
    second_parent = tmp_path / "b"
    second_parent.mkdir()
    second = _lib(second_parent)
    app = _app(second / "apps" / "late")
    monkeypatch.setattr(cat, "discover_library_roots", lambda: [first, second])
    monkeypatch.setattr(cat, "resolve_named_library_root", lambda name: second if name == "b" else None)
    assert cat.resolve_catalog_id("late") == app.resolve()
    assert cat.resolve_catalog_id("late", library="b") == app.resolve()
    assert cat.resolve_catalog_id("late", library="zzz") is None
    assert cat.resolve_catalog_id("absent") is None
    assert cat.resolve_library_app("b", "late") == app.resolve()
    assert cat.resolve_library_app("zzz", "late") is None
    plug = cat.StandardLibraryCatalog()
    assert plug.resolve("late", root=second) == app.resolve()
    assert plug.resolve("late", kind="app") == app.resolve()
    assert plug.apps()["late"] == app.resolve()
    assert plug.apps_in(second)["late"] == app.resolve()
    assert plug.app_manifest(app) == app / "mas.yaml"
    assert plug.datasets() == {}
    assert plug.datasets_in(second) == {}
    assert plug.dataset_file(app) is None
    assert plug.tools() == {}
    assert plug.tool_manifest("nothing") is None


def test_catalog_id_for_app_root():
    assert cat.catalog_id_for_app_root(Path("/x/apps/trip/v2")) == "trip@v2"
    assert cat.catalog_id_for_app_root(Path("/x/apps/solo")) == "solo"


def test_ensure_dataset_supports_app(tmp_path: Path, caplog):
    app = tmp_path / "apps" / "trip" / "v2"
    app.mkdir(parents=True)

    def ds(body: str) -> Path:
        p = tmp_path / "d.yaml"
        p.write_text(body, encoding="utf-8")
        return p

    with caplog.at_level(logging.WARNING):
        cat.ensure_dataset_supports_app(ds("::: ["), app)
        cat.ensure_dataset_supports_app(ds("- a\n"), app)
        cat.ensure_dataset_supports_app(ds("spec: {items: []}\n"), app)
        cat.ensure_dataset_supports_app(ds("spec: {app: 'trip@v2'}\n"), app)
        cat.ensure_dataset_supports_app(ds("metadata: {app: 'trip@v2'}\n"), app)
        assert not caplog.records
        cat.ensure_dataset_supports_app(ds("spec: {app: 'other'}\n"), app)
    assert "does not include app trip@v2" in caplog.text
    cat.StandardLibraryCatalog().check_dataset(ds("spec: {app: 'trip@v2'}\n"), app)


def test_discover_datasets_merges_roots_first_wins(tmp_path: Path, monkeypatch):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    ra, rb = _lib(a), _lib(b)
    for r, val in ((ra, "one"), (rb, "two")):
        (r / "datasets").mkdir()
        (r / "datasets" / "shared.yaml").write_text(DATASET + f"# {val}\n", encoding="utf-8")
    monkeypatch.setattr(cat, "discover_library_roots", lambda: [ra, rb])
    assert cat.discover_datasets()["shared"] == (ra / "datasets/shared.yaml").resolve()


def test_find_tool_manifest_from_directory_entries(tmp_path: Path, monkeypatch):
    root = _lib(tmp_path, "tools:\n  viadir: tools/viadir\n  blank: '  '\n  missing: tools/none\n")
    d = root / "tools" / "viadir"
    d.mkdir(parents=True)
    (d / "z.tool.yaml").write_text("x", encoding="utf-8")
    (d / "a.tool.yaml").write_text("x", encoding="utf-8")
    sub = root / "tools" / "bare"
    sub.mkdir()
    (sub / "t.tool.yaml").write_text("x", encoding="utf-8")
    (root / "tools" / "empty").mkdir()
    monkeypatch.setattr(cat, "discover_library_roots", lambda: [root])
    assert cat.find_tool_manifest("viadir") == (d / "a.tool.yaml").resolve()
    assert cat.find_tool_manifest("bare") == (sub / "t.tool.yaml").resolve()
    assert cat.find_tool_manifest("empty") is None
    assert cat.find_tool_manifest("blank") is None
    assert cat.find_tool_manifest("") is None
    assert cat.find_tool_manifest(None) is None  # type: ignore[arg-type]
    assert cat._tool_manifest_in_dir(tmp_path / "gone") is None
