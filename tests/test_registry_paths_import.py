#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every dotted path a registry or catalogue row names is a module and a name that exist.

A row that points at a module that was moved or never existed fails only when someone selects that plugin; this test
reads the rows instead: the plugin rows of every ``library.yaml`` (through the registry), the aliases and defaults of
the runtime, and the ``contract:`` and ``kernel:`` entries of the testkit catalogue.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import mas.runtime as runtime_pkg
import pytest
import yaml
from mas.runtime.registry import get_registry
from mas.testkit import catalog
from mas.testkit.certify import tree_of

RUNTIME = Path(runtime_pkg.__file__).parent


def _variants() -> list[tuple[str, object]]:
    return [(f"{e.urn}:{name}", v) for e in get_registry().all_entries() for name, v in e.variants.items()]


@pytest.mark.parametrize("row", _variants(), ids=lambda r: r[0])
def test_a_plugin_row_names_a_module_and_a_class_that_exist(row) -> None:
    _, variant = row
    if variant.unavailable():
        pytest.skip(f"needs {variant.unavailable()}")
    assert isinstance(variant.load_class(), type)


def test_every_alias_and_default_resolves_to_a_registered_plugin() -> None:
    registry = get_registry()
    spec = yaml.safe_load((RUNTIME / "aliases.yaml").read_text())["spec"]
    targets = {t for key in ("aliases", "deprecated_aliases") for t in (spec.get(key) or {}).values()}
    urns = {e.urn for e in registry.all_entries()}
    assert sorted(t for t in targets if isinstance(t, str) and t.startswith("mas.") and t not in urns) == []


def test_a_catalogue_contract_is_a_module_and_a_name_that_exist() -> None:
    missing = []
    for kind, entry in catalog.load()["kinds"].items():
        path = entry.get("contract")
        if not path:
            continue
        module, _, name = path.partition(":")
        try:
            target = importlib.import_module(module)
            for part in filter(None, name.split(".")):
                target = getattr(target, part)
        except (ImportError, AttributeError) as exc:
            missing.append(f"{kind}: {path} ({exc})")
    assert missing == []


def test_a_catalogue_kernel_entry_is_a_path_that_exists() -> None:
    bad = []
    for kind, entry in catalog.load()["kinds"].items():
        for part in (entry.get("kit") or {}).get("kernel") or ():
            try:
                tree_of(part, RUNTIME)
            except (FileNotFoundError, ImportError) as exc:
                bad.append(f"{kind}: {part} ({exc})")
    assert bad == []
