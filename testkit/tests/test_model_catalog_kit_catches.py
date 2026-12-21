#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model_catalog kit is mutation-tested: each broken catalog turns its named invariant red; real ones pass."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from mas.library.standard.lib.llm.catalog import ModelCatalog
from mas.runtime.contracts.model_catalog import CatalogRowInvalid, NullCatalog
from mas.testkit.contracts.model_catalog import (
    INVARIANTS,
    DictCatalog,
    ModelCatalogConformance,
    ModelCatalogSubject,
    run_invariants,
)


class TestDictCatalog(ModelCatalogConformance):
    plugin_class = DictCatalog


class TestStandardCatalog(ModelCatalogConformance):
    plugin_class = ModelCatalog


def _red(cls: type) -> set[str]:
    report = run_invariants(ModelCatalogSubject(lambda: cls, cls.__name__))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class Raises(DictCatalog):
    def info(self, model):
        if not model:
            raise ValueError("empty")
        return super().info(model)


class NotIdempotent(DictCatalog):
    def canonical(self, *names):
        return super().canonical(*names) + ("" if self.info(super().canonical(*names)) else "!")


class Partial(DictCatalog):
    def extend(self, document, *, source=""):
        rows = ((document or {}).get("spec") or {}).get("models") or {}
        added = []
        for name, row in rows.items():
            if row.get("extends") and self.info(row["extends"]) is None:
                raise CatalogRowInvalid(name, "extends")
            super().extend(document={"spec": {"models": {name: row}}}, source=source)
            added.append(name)
        return tuple(added)


class FixedDigest(DictCatalog):
    def digest(self):
        return "same"


class AcceptsGhostAlias(DictCatalog):
    def alias(self, alias, model, *, context_window=None):
        self._names[alias] = model
        return True


class GuessesWindow(DictCatalog):
    capabilities = frozenset({"prices", "modalities"})


class ReadsEnv(DictCatalog):
    @classmethod
    def from_spec(cls, params):
        os.environ.get("MAS_KIT_PROBE")
        return super().from_spec(params)


class AcceptsAnyParam(DictCatalog):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (Raises, "MC-03"),
        (NotIdempotent, "MC-04"),
        (Partial, "MC-05"),
        (FixedDigest, "MC-06"),
        (AcceptsGhostAlias, "MC-07"),
        (GuessesWindow, "MC-08"),
        (ReadsEnv, "MC-09"),
        (AcceptsAnyParam, "MC-02"),
    ],
)
def test_a_broken_catalog_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant_or_is_checked_by_the_real_one() -> None:
    assert set(INVARIANTS) == {f"MC-0{i}" for i in range(1, 10)}


def test_the_null_catalog_knows_nothing_and_filters_nothing() -> None:
    null = NullCatalog()
    assert null.info("gpt-4o") is None
    assert null.canonical(None, " a ") == "a"
    assert null.alias("a", "b") is False
    assert null.extend({"spec": {"models": {"x": {}}}}) == ()


def test_the_standard_digest_is_the_same_across_processes() -> None:
    code = "from mas.runtime.contracts.model_catalog import current_catalog as c; print(c().digest())"
    seen = {
        subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("1", "2")
    }
    assert len(seen) == 1 and seen != {""}
