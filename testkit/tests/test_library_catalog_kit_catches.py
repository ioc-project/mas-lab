#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The library_catalog kit is mutation-tested: each broken catalog turns its named invariant red; real ones pass."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from mas.library.standard.plugins.catalog.standard import StandardLibraryCatalog
from mas.testkit.contracts.library_catalog import (
    INVARIANTS,
    DictLibraryCatalog,
    LibraryCatalogConformance,
    LibraryCatalogSubject,
    fake_subject,
    run_invariants,
    subject_for,
)


class TestDictLibraryCatalog(LibraryCatalogConformance):
    plugin_class = DictLibraryCatalog


class TestStandardLibraryCatalog(LibraryCatalogConformance):
    plugin_class = StandardLibraryCatalog

    def over(self, roots):
        return subject_for(StandardLibraryCatalog, "standard", {}).over(roots)


def _red(cls: type) -> set[str]:
    @contextlib.contextmanager
    def over(roots: list[Path]) -> Iterator[object]:
        yield cls(roots)

    report = run_invariants(LibraryCatalogSubject(cls, cls.__name__, over))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class Raises(DictLibraryCatalog):
    def resolve(self, object_id, **kw):
        if not object_id:
            raise ValueError("empty")
        return super().resolve(object_id, **kw)


class LowestIsLatest(DictLibraryCatalog):
    @staticmethod
    def _version_key(name):
        return -int(name[1:])


class TakesPaths(DictLibraryCatalog):
    def resolve(self, object_id, **kw):
        if "/" in object_id:  # reads apps/x/v1 as x@v1
            *_, name, version = object_id.split("/")
            object_id = f"{name}@{version}"
        return super().resolve(object_id, **kw)


class LastWins(DictLibraryCatalog):
    def _merged(self, per_root):
        out = {}
        for root in self.roots:
            out.update(self._with_latest(per_root(root)))
        return out


class SharesItsListing(DictLibraryCatalog):
    def __init__(self, roots=None):
        super().__init__(roots)
        self._memo = {}

    def apps(self):
        return self._memo.setdefault("apps", super().apps())

    def datasets(self):
        return self._memo.setdefault("datasets", super().datasets())

    def tools(self):
        return self._memo.setdefault("tools", super().tools())


class IgnoresClearCache(SharesItsListing):
    def apps(self):
        return dict(super().apps())

    def datasets(self):
        return dict(super().datasets())

    def tools(self):
        return dict(super().tools())


class ListsMissingPaths(DictLibraryCatalog):
    def apps(self):
        return {**super().apps(), "ghost@v1": Path("/nowhere/at/all")}


class ReadsEnv(DictLibraryCatalog):
    def apps(self):
        os.environ.get("MAS_KIT_PROBE")
        return super().apps()


class AcceptsAnyParam(DictLibraryCatalog):
    PARAMS_SCHEMA = {"type": "object"}


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (AcceptsAnyParam, "LC-01"),
        (Raises, "LC-02"),
        (LowestIsLatest, "LC-03"),
        (TakesPaths, "LC-03"),
        (LastWins, "LC-04"),
        (SharesItsListing, "LC-05"),
        (IgnoresClearCache, "LC-06"),
        (ListsMissingPaths, "LC-06"),
        (ReadsEnv, "LC-07"),
    ],
)
def test_a_broken_catalog_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant() -> None:
    assert set(INVARIANTS) == {f"LC-0{i}" for i in range(1, 8)}


def test_the_fake_and_the_standard_catalog_pass_the_kit() -> None:
    assert _red(DictLibraryCatalog) == set()
    standard_subject = subject_for(StandardLibraryCatalog, "standard", {})
    assert {row[0] for row in run_invariants(standard_subject) if row[2] in ("fail", "error")} == set()
    assert fake_subject().name == "DictLibraryCatalog"
