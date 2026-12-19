#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``models.allowed: "*"`` discovers the models of each wire protocol that can list them, in its own way."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mas.runtime.registry.llm_model_discovery import clear_discovered_models, discovered_models
from mas.runtime.registry.llm_provider_registry import discover_wildcard_leaves

OPENAI_LIST = {"data": [{"id": "gpt-x"}, {"id": "gpt-y"}]}
ANTHROPIC_LIST = {"data": [{"type": "model", "id": "claude-a", "display_name": "A"}], "has_more": False}
GEMINI_LIST = {
    "models": [
        {"name": "models/gemini-chat", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed-only", "supportedGenerationMethods": ["embedContent"]},
    ]
}


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_discovered_models()
    yield
    clear_discovered_models()


@pytest.fixture
def endpoint():
    """A loopback server that answers ``GET /v1/models`` with a body chosen per test and records the request."""
    seen: list[dict] = []
    reply: dict = {"body": OPENAI_LIST}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server name
            seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
            data = json.dumps(reply["body"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1", seen, reply
    finally:
        server.shutdown()
        server.server_close()


def _leaf(base: str, protocol: str, **extra):
    return {
        "protocol": protocol,
        "api_base": base,
        "allowed": "*",
        "api_key": {"secret": {"name": "mas_test_no_key", "optional": True}},
        **extra,
    }


@pytest.mark.parametrize("protocol", ["openai", "openresponses", "litellm", "vllm", "groq"])
def test_openai_compatible_protocols_use_the_openai_list(endpoint, protocol):
    base, seen, _reply = endpoint
    discover_wildcard_leaves({"leaf": _leaf(base, protocol)})
    assert [r["path"] for r in seen] == ["/v1/models", "/v1/model/info"]  # then the names a gateway serves
    assert discovered_models(base) == ["gpt-x", "gpt-y"]


def test_anthropic_lists_with_its_own_headers_and_largest_page(endpoint):
    base, seen, reply = endpoint
    reply["body"] = ANTHROPIC_LIST
    discover_wildcard_leaves({"leaf": _leaf(base, "anthropic")})
    assert seen[0]["path"] == "/v1/models?limit=1000"
    assert seen[0]["headers"]["anthropic-version"]
    assert "authorization" not in seen[0]["headers"]
    assert discovered_models(base) == ["claude-a"]


def test_gemini_lists_chat_models_without_the_models_prefix(endpoint):
    base, seen, reply = endpoint
    reply["body"] = GEMINI_LIST
    discover_wildcard_leaves({"leaf": _leaf(base, "gemini")})
    assert seen[0]["path"] == "/v1/models?pageSize=1000"
    assert discovered_models(base) == ["gemini-chat"]


@pytest.mark.parametrize("protocol", ["vertex", "bedrock"])
def test_a_protocol_that_cannot_list_says_so_and_asks_nothing(endpoint, protocol, caplog):
    base, seen, _reply = endpoint
    with caplog.at_level(logging.WARNING, logger="mas.runtime.registry.llm_provider_registry"):
        discover_wildcard_leaves({"leaf": _leaf(base, protocol)})
    assert seen == []
    assert "model discovery skipped" in caplog.text and "map the model names" in caplog.text
    assert discovered_models(base) == []


def test_azure_lists_only_on_a_v1_endpoint_with_its_api_key_header(endpoint, caplog):
    base, seen, _reply = endpoint
    discover_wildcard_leaves({"leaf": _leaf(base, "azure")})
    assert seen[0]["path"] == "/v1/models" and discovered_models(base) == ["gpt-x", "gpt-y"]
    clear_discovered_models()
    seen.clear()
    classic = base.removesuffix("/v1")
    with caplog.at_level(logging.WARNING, logger="mas.runtime.registry.llm_provider_registry"):
        discover_wildcard_leaves({"leaf": _leaf(classic, "azure")})
    assert seen == [] and "deployments" in caplog.text


def test_a_provider_kind_without_a_listing_is_skipped_with_a_warning(endpoint, caplog, monkeypatch):
    base, seen, _reply = endpoint
    from mas.runtime.registry import llm_provider_registry as reg

    class _Bare:
        kind = "bare"
        default_secret = None

    monkeypatch.setattr(reg, "llm_provider_class", lambda kind: _Bare)
    with caplog.at_level(logging.WARNING, logger="mas.runtime.registry.llm_provider_registry"):
        discover_wildcard_leaves({"leaf": _leaf(base, "bare")})
    assert seen == [] and "has no model listing" in caplog.text
