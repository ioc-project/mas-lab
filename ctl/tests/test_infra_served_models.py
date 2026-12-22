#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``models.served``: the real model behind an alias, its hints, and the catalog data that follows (offline)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs
from mas.ctl.session.engine_factory import resolve_model_name
from mas.runtime.engine.llm_model_catalog import default_model_catalog
from mas.runtime.registry import llm_provider_registry as registry
from mas.runtime.registry.llm_provider_registry import (
    infra_model_name,
    leaf_for_model,
    model_for_hint,
    parse_served,
    register_served_models,
)


@pytest.fixture(autouse=True)
def _restore_catalog_aliases() -> Any:
    """An alias an infra registers lives in the process-wide catalog: give it back after each test, and start each
    test without the alias these tests use (an earlier test of the same process may have registered it)."""
    catalog = default_model_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    catalog._alias_index.pop("gemma-worker", None)
    catalog.models.pop("gemma-worker", None)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


_GATEWAY = """\
apiVersion: infra/v1
kind: LLMProxy
metadata: {name: gateway}
spec:
  protocol: openai
  proxy: {api_base: "https://gw.example/v1", api_key: {secret: gw}}
  models:
    served:
      - {model: gemma-4-26b, alias: gemma-worker, hints: [gemma, cheap]}
      - {model: gpt-4o, hints: [smart]}
"""


def _infra(tmp_path: Path, text: str = _GATEWAY):
    path = tmp_path / "gw.yaml"
    path.write_text(text, encoding="utf-8")
    return resolve_infra_refs([str(path)], anchor=tmp_path)


def test_a_served_row_gives_the_alias_the_agent_never_writes(tmp_path: Path) -> None:
    infra = _infra(tmp_path)
    leaf = infra.llm_proxies["gateway"]
    assert leaf["mappings"] == {"gemma-4-26b": "gemma-worker"}
    assert [r["alias"] for r in leaf["served"]] == ["gemma-worker", "gpt-4o"]  # alias defaults to the model
    assert infra_model_name("gemma-4-26b", leaf) == "gemma-worker"
    assert leaf_for_model("gemma-4-26b", infra.llm_proxies)["api_base"] == "https://gw.example/v1"
    assert leaf_for_model("gemma-worker", infra.llm_proxies)["api_base"] == "https://gw.example/v1"


def test_the_alias_gets_the_catalog_data_of_the_real_model(tmp_path: Path) -> None:
    infra = _infra(tmp_path)
    catalog = default_model_catalog()
    assert catalog.get("gemma-worker") is None
    register_served_models(infra.llm_proxies)
    assert catalog.get("gemma-worker") is not None
    assert catalog.get("gemma-worker").name == catalog.get("gemma-4-26b").name
    assert catalog.get("gemma-worker").context_window


def test_a_served_row_can_give_the_window_the_deployment_serves(tmp_path: Path) -> None:
    text = _GATEWAY.replace("alias: gemma-worker,", "alias: gemma-worker, context_window: 131072,")
    infra = _infra(tmp_path, text)
    register_served_models(infra.llm_proxies)
    catalog = default_model_catalog()
    assert catalog.get("gemma-worker").context_window == 131072
    assert catalog.get("gemma-4-26b").context_window != 131072  # the real model's own entry is untouched
    assert catalog.get("gemma-worker").pricing == catalog.get("gemma-4-26b").pricing
    with pytest.raises(InfraResolveError):
        _infra(tmp_path, _GATEWAY.replace("alias: gemma-worker,", "alias: gemma-worker, context_window: 0,"))


def test_a_hint_picks_the_model_when_none_is_named(tmp_path: Path) -> None:
    leaves = _infra(tmp_path).llm_proxies
    assert model_for_hint("Cheap", leaves) == "gemma-4-26b"
    assert model_for_hint("smart", leaves) == "gpt-4o"
    assert model_for_hint("gemma", leaves) == "gemma-4-26b"  # a hint, and also part of the model name
    assert model_for_hint("gpt", leaves) == "gpt-4o"  # only part of a model name
    assert model_for_hint("x", {}) is None
    with pytest.raises(ValueError, match="matches no served model.*cheap.*smart"):
        model_for_hint("fast", leaves)
    two = {
        "a": {"served": [{"model": "m1", "alias": "m1", "hints": ["h"]}]},
        "b": {"served": [{"model": "m2", "alias": "m2", "hints": ["h"]}]},
    }
    with pytest.raises(ValueError, match="several served models: m1, m2"):
        model_for_hint("h", two)


def test_resolve_model_name_uses_the_hint_below_a_named_model(tmp_path: Path) -> None:
    infra = _infra(tmp_path)
    hinted = {"spec": {"models": [{"id": "main", "model": "any", "hint": "cheap"}]}}
    assert resolve_model_name(hinted, infra) == "gemma-worker"
    from mas.ctl.session.engine_factory import UnresolvedModelError

    unknown = {"spec": {"models": [{"id": "main", "model": "any", "hint": "fast"}]}}
    with pytest.raises(UnresolvedModelError, match="matches no served model"):
        resolve_model_name(unknown, infra)
    named = {"spec": {"models": [{"id": "main", "model": "gpt-4o", "hint": "cheap"}]}}
    assert resolve_model_name(named, infra) == "gpt-4o"


def test_a_row_must_name_its_model_and_mappings_must_agree() -> None:
    assert parse_served(None) == [] and parse_served([{"model": "m", "hints": "x"}]) == [
        {"model": "m", "alias": "m", "hints": ["x"]}
    ]
    for bad in ("nope", [{"alias": "a"}], [{"model": "m"}, {"model": "m"}]):
        with pytest.raises(ValueError):
            parse_served(bad)


def test_a_row_and_a_mapping_for_one_model_must_not_disagree(tmp_path: Path) -> None:
    text = _GATEWAY + "    mappings: {gemma-4-26b: other-name}\n"
    with pytest.raises(InfraResolveError, match="keep one"):
        _infra(tmp_path, text)


def test_an_alias_with_no_declared_model_is_said_once(caplog: Any) -> None:
    registry._WARNED.clear()
    legacy = {"gw": {"mappings": {"mystery-worker": "mystery-worker-v2"}}}
    with caplog.at_level(logging.WARNING):
        register_served_models(legacy)
        register_served_models(legacy)
    said = [r.getMessage() for r in caplog.records if "not declared" in r.getMessage()]
    assert len(said) == 1 and "models.served" in said[0] and "mystery-worker" in said[0]
    registry._WARNED.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        register_served_models({"gw": {"mappings": {"gpt-4o": "azure/gpt-4o"}}})  # the catalog knows it
        register_served_models({"gw": {"served": [{"model": "unlisted-xyz", "alias": "u", "hints": []}]}})
    messages = [r.getMessage() for r in caplog.records]
    assert not any("not declared" in m for m in messages)
    assert any("served model 'unlisted-xyz' is not in the model catalog" in m for m in messages)


# --- mas-ctl validate warns about a model the catalog does not know ---------------


def _warnings(document: dict[str, Any], kind: str) -> list[tuple[str, str]]:
    from mas.ctl.validate.validator import validate_data

    result = validate_data(document, kind=kind)
    assert result.ok
    return [
        (i.path, i.message)
        for i in result.issues
        if i.level == "warning" and ("catalog" in i.message or "declared" in i.message)
    ]


def _infra_doc(models: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": "infra/v1",
        "kind": "LLMProxy",
        "metadata": {"name": "gw"},
        "spec": {"proxy": {"api_base": "https://gw.example/v1", "api_key": {"secret": "gw"}}, "models": models},
    }


def test_validate_warns_for_a_served_model_the_catalog_does_not_know() -> None:
    found = _warnings(
        _infra_doc({"served": [{"model": "gemma4", "alias": "gemma-worker"}, {"model": "gemma", "alias": "g"}]}),
        "infra",
    )
    assert [path for path, _ in found] == ["spec.models.served[1].model"]  # gemma4 is a catalog alias, gemma is not
    assert "'gemma'" in found[0][1] and "models.generation" not in found[0][1]


def test_validate_warns_for_a_mapping_whose_real_model_is_not_declared() -> None:
    found = _warnings(_infra_doc({"mappings": {"mystery-worker": "mystery-v2", "gpt-4o": "azure/gpt-4o"}}), "infra")
    assert [path for path, _ in found] == ["spec.models.mappings.mystery-worker"]
    assert "models.served" in found[0][1]
    covered = _infra_doc(
        {"mappings": {"mystery-worker": "mystery-v2"}, "served": [{"model": "gemma4", "alias": "mystery-worker"}]}
    )
    assert _warnings(covered, "infra") == []


def test_validate_warns_for_an_agent_model_the_catalog_does_not_know() -> None:
    agent = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "a"},
        "spec": {
            "description": "d",
            "models": [
                {"id": "main", "model": "gemma-worker"},
                {"id": "any", "model": "any"},
                {"id": "k", "model": "gemma4"},
            ],
        },
    }
    found = _warnings(agent, "agent")
    assert [path for path, _ in found] == ["spec.models[main].model"]


def test_a_model_a_library_describes_is_known_to_validate_and_to_infra_resolution(tmp_path: Path, monkeypatch) -> None:
    # Kills: a private library's fine-tune that mas-ctl validate calls unknown, or that a run cannot look up.
    from mas import library_catalog

    lib = tmp_path / "mylib"
    (lib / "models").mkdir(parents=True)
    (lib / "models" / "ft.yaml").write_text(
        "apiVersion: mas/v1\nkind: LlmModelCatalog\nmetadata: {name: ft, version: '1'}\n"
        "spec:\n  models:\n    acme/sre-ft:\n      extends: gemma4\n      context_window: 32768\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(library_catalog, "discover_library_roots", lambda *a: [lib])
    monkeypatch.setattr(library_catalog, "_MODEL_FILES_LOADED", set())
    agent = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "a"},
        "spec": {"description": "d", "models": [{"id": "main", "model": "acme/sre-ft"}]},
    }
    assert _warnings(agent, "agent") == []
    assert default_model_catalog().get("acme/sre-ft").context_window == 32768
    monkeypatch.setattr(library_catalog, "_MODEL_FILES_LOADED", set())
    _infra(tmp_path)  # resolving an infra reads the libraries' models too
    assert default_model_catalog().get("acme/sre-ft") is not None
