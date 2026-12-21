#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model discovery for an LLMProxy leaf with ``models.allowed: "*"``: the name rule, the endpoint, the router."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mas.library.standard.lib.llm import discovery as disc
from mas.library.standard.lib.llm.discovery import (
    ModelListing,
    clear_discovered_models,
    discover_models,
    discovered_models,
    normalize_allowed,
    resolve_discovered_model,
)
from mas.library.standard.lib.llm.served import discover_wildcard_leaves, infra_model_name, leaf_for_model
from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

PROXY_IDS = [
    "azure/gpt-4o-mini",
    "azure/gpt-4o",
    "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0",
    "bedrock/global.anthropic.claude-sonnet-4-5-20250929-v1:0",
]


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_discovered_models()
    yield
    clear_discovered_models()


def test_resolver_exact_id_wins_and_unknown_names_are_unchanged():
    assert resolve_discovered_model("azure/gpt-4o", PROXY_IDS) == "azure/gpt-4o"
    assert resolve_discovered_model("no-such-model", PROXY_IDS) == "no-such-model"
    assert resolve_discovered_model("gpt-4o", []) == "gpt-4o"


def test_resolver_exact_discovered_id_beats_its_own_segment_candidates():
    # "gpt-4o" is itself an id here, and "azure/gpt-4o" also matches it: the exact id wins, no ambiguity.
    assert resolve_discovered_model("gpt-4o", ["gpt-4o", "azure/gpt-4o"]) == "gpt-4o"


def test_resolver_segment_match_does_not_match_a_longer_segment():
    assert resolve_discovered_model("gpt-4o", PROXY_IDS) == "azure/gpt-4o"
    assert resolve_discovered_model("gpt-4o-mini", PROXY_IDS) == "azure/gpt-4o-mini"


def test_resolver_dated_version_stem_matches_the_whole_family_name():
    assert (
        resolve_discovered_model("claude-haiku-4-5", PROXY_IDS)
        == "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
    )
    # A partial family token is not a model: "haiku-4-5" does not stand for the haiku id.
    assert resolve_discovered_model("haiku-4-5", PROXY_IDS) == "haiku-4-5"


def test_resolver_several_candidates_raise_naming_them():
    with pytest.raises(ValueError) as err:
        resolve_discovered_model("gpt-4o", ["azure/gpt-4o", "openai/gpt-4o"])
    message = str(err.value)
    assert "'gpt-4o' matches several discovered models" in message
    assert "azure/gpt-4o" in message and "openai/gpt-4o" in message
    assert "add a mapping" in message


def test_mapping_wins_over_discovery(monkeypatch):
    base = "http://127.0.0.1:9/v1"
    monkeypatch.setattr(disc, "_DIRECTORY", StandardProviderDirectory(sources=("scan",)))
    disc._record(base, PROXY_IDS)
    leaf = {"api_base": base, "allowed": "*", "mappings": {"gpt-4o": "azure/gpt-4o-mini"}}
    assert infra_model_name("gpt-4o", leaf) == "azure/gpt-4o-mini"
    assert infra_model_name("claude-haiku-4-5", leaf) == ("bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0")


def test_wildcard_normalization_string_and_list_agree_and_mixing_is_refused():
    assert normalize_allowed("*") == normalize_allowed(["*"]) == ["*"]
    assert normalize_allowed([]) == []
    with pytest.raises(ValueError, match="cannot be mixed"):
        normalize_allowed(["*", "gpt-4o"])


@pytest.fixture
def fake_models(request):
    """A loopback OpenAI-style ``/models`` endpoint. ``request.param`` is ``(status, body)`` for ``/v1/models``."""
    status, body = request.param
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server name
            hits.append(self.path)
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1", hits
    finally:
        server.shutdown()
        server.server_close()


_LIST = {"object": "list", "data": [{"id": i, "object": "model"} for i in PROXY_IDS]}


@pytest.mark.parametrize("fake_models", [(200, _LIST)], indirect=True)
def test_discover_returns_ids_and_second_call_does_not_hit_the_server(fake_models):
    base, hits = fake_models
    assert discover_models(base, ModelListing(url=f"{base}/models")) == sorted(PROXY_IDS)  # the directory sorts
    assert discover_models(base + "/", ModelListing(url=f"{base}/models")) == sorted(
        PROXY_IDS
    )  # same endpoint, trailing slash ignored
    assert hits == ["/v1/models"]


@pytest.mark.parametrize("fake_models", [(500, {"error": "down"})], indirect=True)
def test_http_500_warns_and_returns_no_models(fake_models, caplog):
    base, _hits = fake_models
    with caplog.at_level(logging.WARNING, logger="mas.library.standard.lib.llm.discovery"):
        assert discover_models(base, ModelListing(url=f"{base}/models")) == []
    assert f"model discovery failed for {base}/models" in caplog.text
    assert "HTTP 500" in caplog.text


@pytest.mark.parametrize("fake_models", [(200, b"<html>not json</html>")], indirect=True)
def test_invalid_json_warns_and_returns_no_models(fake_models, caplog):
    base, _hits = fake_models
    with caplog.at_level(logging.WARNING, logger="mas.library.standard.lib.llm.discovery"):
        assert discover_models(base, ModelListing(url=f"{base}/models")) == []
    assert "model discovery failed" in caplog.text


@pytest.mark.parametrize("fake_models", [(200, _LIST)], indirect=True)
def test_router_sends_a_short_name_to_the_discovering_leaf(fake_models):
    base, hits = fake_models
    leaves = {
        "local": {
            "api_base": base,
            "allowed": "*",
            "api_key": {"secret": {"name": "mas_test_no_key", "optional": True}},
        },
        "other": {"api_base": "http://127.0.0.1:9/v1", "allowed": ["some-other-model"]},
    }
    discover_wildcard_leaves(leaves)
    assert hits == ["/v1/models", "/v1/model/info"]  # then a gateway is asked what stands behind the names

    routed = leaf_for_model("claude-haiku-4-5", leaves)
    assert routed["api_base"] == base
    assert infra_model_name("claude-haiku-4-5", routed) == ("bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0")
    assert leaf_for_model("some-other-model", leaves)["api_base"] == "http://127.0.0.1:9/v1"


@pytest.mark.parametrize("fake_models", [(200, _LIST)], indirect=True)
def test_provider_setup_discovers_before_routing(fake_models):
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    base, hits = fake_models
    leaves = {
        "local": {
            "api_base": base,
            "allowed": ["*"],
            "api_key": {"secret": {"name": "mas_test_no_key", "optional": True}},
        },
        "other": {"api_base": "http://127.0.0.1:9/v1", "allowed": ["some-other-model"]},
    }
    registry = llm_providers_from_manifest(None, llm_proxies=leaves)
    assert hits == ["/v1/models", "/v1/model/info"]  # then a gateway is asked what stands behind the names
    assert discovered_models(base) == sorted(PROXY_IDS)
    # The provider registry routes the canonical id (the engine resolves the short name first).
    haiku = "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert registry.provider_for(haiku) is not registry.provider_for("some-other-model")


def test_resolve_model_recursive_follows_the_same_discovery_rule(monkeypatch):
    from mas.library.standard.lib.llm.catalog import resolve_model_recursive

    base = "http://127.0.0.1:9/v1"
    monkeypatch.setattr(disc, "_DIRECTORY", StandardProviderDirectory(sources=("scan",)))
    disc._record(base, PROXY_IDS)
    spec = {"api_base": base, "models": {"allowed": "*", "mappings": {"default": "gpt-4o"}}}
    assert resolve_model_recursive("claude-haiku-4-5", spec) == (
        "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
    )
    assert resolve_model_recursive("default", spec) == "azure/gpt-4o"
    assert resolve_model_recursive("claude-haiku-4-5", {"models": {"allowed": "*"}}) == "claude-haiku-4-5"


def test_discovery_results_live_in_the_provider_directory_and_have_a_snapshot_key(monkeypatch):
    monkeypatch.setattr(disc, "_DIRECTORY", StandardProviderDirectory(sources=("scan",)))
    empty = disc.discovery_snapshot_key()
    disc._record("http://gw.example/v1/", PROXY_IDS)
    listing = disc.discovery_directory().listings("llm")[0]
    assert (listing.provider, listing.claim, listing.source) == ("http://gw.example/v1", "discovered", "scan")
    assert disc.discovered_models("http://gw.example/v1") == list(PROXY_IDS)
    assert disc.discovery_snapshot_key() != empty
    disc.mark_discovery_failed("http://down.example/v1")
    assert disc.was_discovered("http://down.example/v1") and disc.discovered_models("http://down.example/v1") == []


def test_two_catch_all_leaves_are_refused_only_for_a_name_no_leaf_owns() -> None:
    leaves = {
        "a": {"api_base": "http://a/v1"},
        "b": {"api_base": "http://b/v1"},
        "owner": {"api_base": "http://o/v1", "allowed": ["gpt-owned"]},
    }
    assert leaf_for_model("gpt-owned", leaves)["api_base"] == "http://o/v1"  # an explicit owner settles it
    with pytest.raises(ValueError, match="two LLMProxy leaves claim all models"):
        leaf_for_model("anything-else", leaves)
    with pytest.raises(ValueError, match="two LLMProxy leaves claim all models"):
        leaf_for_model("", {k: leaves[k] for k in ("a", "b")})


def test_a_tie_over_another_name_does_not_refuse_the_name_asked() -> None:
    leaves = {
        "a": {"api_base": "http://a/v1", "allowed": ["x", "shared"]},
        "b": {"api_base": "http://b/v1", "allowed": ["y", "shared"]},
    }
    assert leaf_for_model("x", leaves)["api_base"] == "http://a/v1"
    with pytest.raises(ValueError, match="'shared' is claimed by more than one"):
        leaf_for_model("shared", leaves)


@pytest.mark.parametrize("fake_models", [(200, _LIST)], indirect=True)
async def test_a_running_loop_discovers_through_the_directory_and_a_refresh_asks_again(fake_models):
    from mas.library.standard.lib.llm.discovery import arefresh_discovery, discovery_directory
    from mas.library.standard.lib.llm.served import adiscover_wildcard_leaves

    base, hits = fake_models
    leaves = {
        "gw": {"api_base": base, "allowed": "*", "api_key": {"secret": {"name": "mas_test_no_key", "optional": True}}}
    }
    await adiscover_wildcard_leaves(leaves)
    await adiscover_wildcard_leaves(leaves)  # asked once per endpoint
    assert hits == ["/v1/models", "/v1/model/info"]
    (listing,) = discovery_directory().listings("llm")
    assert (listing.claim, listing.source, listing.ok) == ("discovered", "scan", True)
    assert discovered_models(base) == sorted(PROXY_IDS)
    await arefresh_discovery()  # the host's timer: every endpoint again
    assert hits.count("/v1/models") == 2


@pytest.mark.parametrize("fake_models", [(500, {"error": "down"})], indirect=True)
async def test_a_failed_endpoint_is_recorded_with_its_reason_and_a_refresh_can_recover_it(fake_models, caplog):
    from mas.library.standard.lib.llm.discovery import arefresh_discovery, discovery_directory
    from mas.library.standard.lib.llm.served import adiscover_wildcard_leaves

    base, hits = fake_models
    leaves = {
        "gw": {"api_base": base, "allowed": "*", "api_key": {"secret": {"name": "mas_test_no_key", "optional": True}}}
    }
    with caplog.at_level(logging.WARNING, logger="mas.library.standard.lib.llm.discovery"):
        await adiscover_wildcard_leaves(leaves)
    assert "model discovery failed" in caplog.text and discovered_models(base) == []
    (listing,) = discovery_directory().listings("llm")
    assert listing.ok is False and "HTTP 500" in listing.error
    await arefresh_discovery()
    assert hits.count("/v1/models") == 2  # the failed endpoint is asked again by a refresh, never by a second call
