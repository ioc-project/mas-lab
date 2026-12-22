#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which LLMProxy leaf serves a model: served rows, hints, mappings, wildcard discovery set-up."""

from __future__ import annotations

import logging

import mas.library.standard.lib.llm.served as served
import pytest
from mas.library.standard.lib.llm.discovery import ModelListing, ModelListingUnsupported, clear_discovered_models
from mas.runtime.contracts.model_catalog import current_catalog
from mas.runtime.secrets.errors import SecretRefError


@pytest.fixture(autouse=True)
def _isolate():
    catalog = current_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    warned = set(served._WARNED)
    clear_discovered_models()
    yield
    clear_discovered_models()
    served._WARNED.clear()
    served._WARNED.update(warned)
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


def test_parse_served_fills_alias_and_normalises_hints():
    rows = served.parse_served(
        [
            {"model": " m1 ", "hints": "fast"},
            {"model": "m2", "alias": "two", "hints": [" a ", ""], "context_window": "4096"},
        ]
    )
    assert rows == [
        {"model": "m1", "alias": "m1", "hints": ["fast"]},
        {"model": "m2", "alias": "two", "hints": ["a"], "context_window": 4096},
    ]
    assert served.parse_served(None) == [] and served.parse_served([]) == []


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("nope", "expected a list"),
        ([{"alias": "x"}], "needs `model`"),
        (["str"], "needs `model`"),
        ([{"model": "a"}, {"model": "a"}], "declared twice"),
        ([{"model": "a", "context_window": 0}], "context_window"),
        ([{"model": "a", "context_window": "abc"}], "context_window"),
    ],
)
def test_parse_served_rejects_bad_rows(raw, message):
    with pytest.raises(ValueError, match=message):
        served.parse_served(raw, where="x")


def test_infra_model_name_follows_mappings_and_detects_cycles():
    leaf = {"mappings": {"a": "b", "b": "real", "same": "same", "blank": ""}}
    assert served.infra_model_name("a", leaf) == "real"
    assert served.infra_model_name("same", leaf) == "same"
    assert served.infra_model_name("blank", leaf) == "blank"
    assert served.infra_model_name("zzz", None) == "zzz"
    with pytest.raises(ValueError, match="cycle"):
        served.infra_model_name("x", {"mappings": {"x": "y", "y": "x"}})


def test_infra_model_name_wildcard_uses_discovered_ids(monkeypatch):
    monkeypatch.setattr(served, "discovered_models", lambda base: {"org/Big-Model": "org/Big-Model"})
    seen = {}

    def resolve(name, found):
        seen["args"] = (name, found)
        return "resolved"

    monkeypatch.setattr(served, "resolve_discovered_model", resolve)
    assert served.infra_model_name("big", {"allowed": "*", "api_base": "http://h/v1"}) == "resolved"
    assert seen["args"][0] == "big"


def test_model_for_hint_prefers_hint_rows_over_name_matches():
    leaves = {
        "a": {"served": [{"model": "vendor/alpha-large", "alias": "alpha", "hints": ["big"]}]},
        "b": {"served": [{"model": "vendor/beta", "alias": "beta", "hints": ["small"]}, "junk"]},
    }
    assert served.model_for_hint("BIG", leaves) == "vendor/alpha-large"
    assert served.model_for_hint("beta", leaves) == "vendor/beta"
    assert served.model_for_hint("", leaves) is None
    assert served.model_for_hint("x", {"a": {}}) is None
    with pytest.raises(ValueError, match="matches no served model.*big"):
        served.model_for_hint("nothing", leaves)
    with pytest.raises(ValueError, match="several served models"):
        served.model_for_hint("vendor", leaves)


def test_register_served_models_aliases_and_warns_once(caplog):
    catalog = current_catalog()
    leaves = {
        "gw": {
            "served": [
                {"model": "gpt-4o", "alias": "my-gpt", "hints": []},
                {"model": "totally-unknown-model-q", "alias": "uq", "hints": []},
            ],
            "mappings": {"mystery-src": "mystery-dst", "my-gpt": "gpt-4o", "gpt-4o": "x"},
        }
    }
    with caplog.at_level(logging.WARNING):
        served.register_served_models(leaves)
        served.register_served_models(leaves)
        served.register_served_models(None)
    assert catalog.canonical("my-gpt") == "gpt-4o"
    texts = [r.getMessage() for r in caplog.records]
    assert sum("totally-unknown-model-q" in t for t in texts) == 1
    assert sum("mystery-src" in t and "not declared" in t for t in texts) == 1


def test_register_gateway_aliases_resolves_through_provider_prefix():
    catalog = current_catalog()
    served.register_gateway_aliases({"my-gw-alias": "hosted_vllm/gpt-4o", "gpt-4o": "ignored", "nope-x": "a/b-unknown"})
    assert catalog.canonical("my-gw-alias") == "gpt-4o"
    assert catalog.info("nope-x") is None


def test_advertised_models():
    assert served.advertised_models({}) == (set(), True)
    leaf = {
        "allowed": ["m1"],
        "served": [{"model": "real", "alias": "al", "hints": []}],
        "mappings": {"src": "dst", " ": "x", "e": ""},
    }
    names, star = served.advertised_models(leaf)
    assert not star
    assert names == {"m1", "real", "al", "src", "dst", "e", "x"}


def test_advertised_models_wildcard_includes_discovered(monkeypatch):
    monkeypatch.setattr(served, "discovered_models", lambda base: {"found-1": "found-1"})
    names, star = served.advertised_models({"allowed": "*", "api_base": "http://h/v1"})
    assert names == {"found-1"} and not star


def test_leaf_for_model_routing():
    one = {"allowed": ["a"]}
    assert served.leaf_for_model("anything", {"only": one}) == one
    with pytest.raises(KeyError):
        served.leaf_for_model("m", {})
    assert served.leaf_for_model("m", {}, default={"d": 1}) == {"d": 1}
    leaves = {
        "one": {"allowed": ["alpha"], "mappings": {"a2": "alpha"}},
        "two": {"allowed": ["beta"]},
        "star": {},
    }
    assert served.leaf_for_model("alpha", leaves) is not None
    assert served.leaf_for_model("alpha", leaves)["allowed"] == ["alpha"]
    assert served.leaf_for_model("beta", leaves)["allowed"] == ["beta"]
    assert served.leaf_for_model("a2", leaves)["allowed"] == ["alpha"]
    assert served.leaf_for_model("other", leaves) == {}  # only the default owner takes an unclaimed name
    with pytest.raises(KeyError, match="not claimed"):
        served.leaf_for_model("other", {"one": {"allowed": ["alpha"]}, "two": {"allowed": ["beta"]}})
    fallback = {"allowed": ["z"]}
    assert (
        served.leaf_for_model("", {"one": {"allowed": ["a"]}, "two": {"allowed": ["b"]}}, default=fallback) == fallback
    )


def test_leaf_for_model_conflicts():
    with pytest.raises(ValueError, match="claimed by more than one"):
        served.leaf_for_model("m", {"a": {"allowed": ["m"]}, "b": {"allowed": ["m"]}})
    with pytest.raises(ValueError, match="all models"):
        served.leaf_for_model("m", {"a": {}, "b": {}})


def test_leaf_for_model_discovered_beats_nothing(monkeypatch):
    monkeypatch.setattr(
        served, "discovered_models", lambda base: {"disc-model": "disc-model"} if base == "http://w/v1" else {}
    )
    leaves = {"wild": {"allowed": "*", "api_base": "http://w/v1"}, "named": {"allowed": ["x"]}}
    assert served.leaf_for_model("disc-model", leaves)["allowed"] == "*"


def test_wildcard_endpoints_skip_leaves_without_a_base(caplog):
    leaves = {
        "nobase": {"allowed": "*"},
        "explicit": {"allowed": ["x"], "api_base": "http://e/v1"},
        "wild": {"allowed": "*", "api_base": "http://w/v1"},
        "dup": {"allowed": "*", "api_base": "http://w/v1"},
    }
    with caplog.at_level(logging.WARNING):
        endpoints = served._wildcard_endpoints(leaves)
    assert list(endpoints) == ["http://w/v1"]
    assert "needs api_base" in caplog.text


def test_prepare_builds_a_listing_request_or_warns(caplog, monkeypatch):
    leaf = {
        "protocol": "openai",
        "api_base": "http://localhost:9/v1",
        "api_key": {"secret": {"name": "nope-key", "optional": True}},
    }
    prepare = served._prepare("leaf", leaf, "http://localhost:9/v1")
    listing, key = prepare()
    assert isinstance(listing, ModelListing)
    assert key == ""
    with caplog.at_level(logging.WARNING):
        bad = served._prepare("leaf", {"protocol": "openai"}, "http://remote.example/v1")
        with pytest.raises(SecretRefError):  # no key for a foreign host
            bad()
    assert "model discovery skipped" in caplog.text

    class NoListing:
        pass

    monkeypatch.setattr(served, "llm_provider_class", lambda kind: NoListing)
    with pytest.raises(ModelListingUnsupported):
        served._prepare("leaf", leaf, "http://localhost:9/v1")()


def test_discover_wildcard_leaves_without_wildcards_does_nothing():
    served.discover_wildcard_leaves({"a": {"allowed": ["x"]}})
    served.discover_wildcard_leaves(None)
