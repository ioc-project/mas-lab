#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/ci_certify_scope.py (which plugins a pull request certifies), on the repository's own source."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SLIM = "library-ioa/src/library_ioa/plugins/slim/actor.py"


@pytest.fixture(scope="module")
def mod():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("ci_certify_scope", ROOT / "scripts" / "ci_certify_scope.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


def test_a_change_to_one_plugin_certifies_that_plugin_and_those_that_import_it(mod) -> None:
    # kills: a plugin change that certifies every plugin (the slow run), or none
    chosen = mod.scope([SLIM])
    assert chosen is not None and SLIM in chosen
    assert len(chosen) < 12, chosen


def test_a_change_to_the_kernel_reaches_every_plugin(mod) -> None:
    # kills: a runtime change that certifies only the files it names
    chosen = mod.scope(["runtime/src/mas/runtime/kernel/orchestrator.py"])
    assert chosen is not None and len(chosen) > 100


def test_a_change_to_a_helper_reaches_the_plugins_that_import_it(mod) -> None:
    # kills: a shared helper whose users are not certified
    helper = "library-standard/src/mas/library/standard/lib/limits.py"
    chosen = mod.scope([helper])
    assert chosen is not None and helper in chosen and len(chosen) > 1


@pytest.mark.parametrize(
    "path",
    [
        "library-standard/pyproject.toml",
        "runtime/pyproject.toml",
        "library-standard/src/mas/library/standard/plugins/brand_new_file.py",
    ],
)
def test_a_change_that_cannot_be_placed_certifies_everything(mod, path) -> None:
    # kills: packaging or a new source file being treated as touching nothing
    assert mod.scope([path]) is None


def test_documents_and_the_kit_alone_add_nothing(mod) -> None:
    paths = ["docs/references/verify.md", "testkit/src/mas/testkit/contracts/retrier.py"]
    assert mod.scope(paths) == sorted(paths)


def test_the_scope_is_listed_once_each_and_in_order(mod) -> None:
    chosen = mod.scope([SLIM, SLIM, "README.md"])
    assert chosen == sorted(set(chosen))


def test_a_machine_spec_is_placed_by_the_code_that_loads_it(mod) -> None:
    # kills: a spec file (data with no module beside it) certifying every plugin
    spec = "runtime/src/mas/runtime/machines/specs/wallet.yaml"
    assert mod.scope([spec]) is not None
    assert mod.scope(["runtime/src/mas/runtime/machines/specs/nobody_loads_this.yaml"]) is None
