#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model names: the catalog id is the model's own name; a gateway's names for it are learned from the gateway."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mas.library.standard.lib.llm.discovery import (
    ModelListing,
    clear_discovered_models,
    discover_gateway_aliases,
    parse_gateway_aliases,
)
from mas.library.standard.lib.llm.served import discover_wildcard_leaves, register_gateway_aliases
from mas.runtime.contracts.model_catalog import current_catalog


@pytest.fixture(autouse=True)
def _restore_catalog() -> object:
    catalog = current_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


@pytest.mark.parametrize(
    "name",
    [
        "google/gemma-4-26B-A4B-it",  # the repo id, as Hugging Face and vLLM write it
        "google/gemma-4-26b-a4b-it",  # same, any case
        "gemma4",
        "onprem/gemma4",
        "gemma-4-26b-a4b-it-node1-a100-0",  # the old catalog id
    ],
)
def test_every_spelling_of_an_open_model_is_one_catalog_entry(name: str) -> None:
    # Kills: a catalog keyed by a deployment name, or a lookup that is case-sensitive on a repo id.
    assert current_catalog().canonical(name) == "google/gemma-4-26B-A4B-it"
    assert current_catalog().info(name).context_window == 262144


def test_open_models_are_named_by_their_repo_id_and_vendor_models_by_their_own_name() -> None:
    assert current_catalog().canonical("gpt-oss") == "openai/gpt-oss-120b"
    assert current_catalog().canonical("llama3.2:latest") == "meta-llama/Llama-3.2-3B-Instruct"
    assert current_catalog().canonical("azure/gpt-4o") == "gpt-4o"  # the provider is not part of the name
    assert current_catalog().canonical("bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0") == "claude-haiku-4-5"


_INFO = {
    "data": [
        {"model_name": "gemma-worker", "litellm_params": {"model": "hosted_vllm/google/gemma-4-26B-A4B-it"}},
        {"model_name": "mystery", "litellm_params": {"model": "hosted_vllm/acme/mystery-1"}},
        {"model_name": "gpt-4o", "litellm_params": {"model": "azure/gpt-4o"}},
        {"model_name": "broken", "litellm_params": "nope"},
        "junk",
    ]
}


def test_the_gateway_reply_is_read_leniently() -> None:
    assert parse_gateway_aliases(_INFO) == {
        "gemma-worker": "hosted_vllm/google/gemma-4-26B-A4B-it",
        "mystery": "hosted_vllm/acme/mystery-1",
        "gpt-4o": "azure/gpt-4o",
    }
    assert parse_gateway_aliases({"data": "x"}) == {} and parse_gateway_aliases(None) == {}


def test_a_gateway_name_resolves_to_the_model_behind_it() -> None:
    # Kills: an alias that must be written in the infra when the gateway already says what it serves.
    register_gateway_aliases(parse_gateway_aliases(_INFO))
    catalog = current_catalog()
    assert current_catalog().canonical("gemma-worker") == "google/gemma-4-26B-A4B-it"
    assert catalog.info("gemma-worker").context_window == 262144
    assert catalog.info("mystery") is None  # a model the catalog does not know stays unknown
    assert current_catalog().canonical("gpt-4o") == "gpt-4o"  # a name the catalog knows keeps its own entry


@pytest.fixture
def gateway():
    hits: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append((self.path, self.headers.get("Authorization", "")))
            body = {"/v1/model/info": _INFO, "/v1/models": {"data": [{"id": "gemma-worker"}]}}.get(self.path)
            body = json.dumps(body).encode() if body else b"{}"
            self.send_response(200 if body != b"{}" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", hits
    finally:
        server.shutdown()
        server.server_close()


def test_aliases_are_asked_from_the_model_info_beside_the_listing_with_the_key(gateway) -> None:
    base, hits = gateway
    listing = ModelListing(
        url=f"{base}/v1/models", key_header=("Authorization", "Bearer "), aliases_url=f"{base}/v1/model/info"
    )
    assert discover_gateway_aliases(listing, key="k1")["gemma-worker"].endswith("gemma-4-26B-A4B-it")
    assert hits == [("/v1/model/info", "Bearer k1")]


def test_an_endpoint_that_is_not_a_gateway_gives_no_aliases(gateway) -> None:
    base, _hits = gateway
    assert discover_gateway_aliases(ModelListing(url=f"{base}/x", aliases_url=f"{base}/other/info")) == {}  # 404
    assert discover_gateway_aliases(ModelListing(url=f"{base}/v1/models")) == {}  # a protocol with no such url
    assert discover_gateway_aliases(ModelListing(url="x", aliases_url="http://127.0.0.1:1/info")) == {}  # unreachable


def test_a_wildcard_leaf_learns_what_its_gateway_serves(gateway) -> None:
    # Kills: a leaf with `allowed: "*"` on a gateway that still needs a `models.served` row to know its model.
    base, _hits = gateway
    clear_discovered_models()
    discover_wildcard_leaves(
        {
            "gw": {
                "api_base": f"{base}/v1",
                "allowed": "*",
                "api_key": {"secret": {"name": "mas_no_key", "optional": True}},
            }
        }
    )
    assert current_catalog().canonical("gemma-worker") == "google/gemma-4-26B-A4B-it"
    clear_discovered_models()
