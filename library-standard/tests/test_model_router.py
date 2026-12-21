#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``models.router``: a model_router plugin picks the served model for each call; the ``rules`` router."""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from mas.library.standard.lib.llm.model_routing import ModelRouting
from mas.library.standard.lib.llm.providers import iter_model_provider_specs, routed_provider
from mas.library.standard.plugins.model_router.rules import RulesRouter
from mas.runtime.contracts.model_catalog import current_catalog
from mas.runtime.contracts.model_router import RouteCandidate, RouteRequest, RoutingError
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.registry.llm_model_router import build_router, modalities_of
from mas.runtime.registry.llm_provider_registry import LLMProviderRegistry


@pytest.fixture(autouse=True)
def _restore_catalog_aliases() -> Any:
    """An alias an infra registers lives in the process-wide catalog: give it back after each test."""
    catalog = current_catalog()
    saved, models = dict(catalog._alias_index), dict(catalog.models)
    yield
    catalog._alias_index.clear()
    catalog._alias_index.update(saved)
    catalog.models.clear()
    catalog.models.update(models)


_CANDIDATES = [
    RouteCandidate(model="gemma4", hints=("cheap", "local"), leaf="gw"),
    RouteCandidate(model="gpt-4o", hints=("strong", "vision"), leaf="gw"),
]
_IMAGE = [
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "what is this"},
            {"type": "image", "media_type": "image/png", "data": "AAAA"},
        ],
    }
]


def RoutedProvider(inner: Any, router: Any, candidates: Any) -> LLMProviderRegistry:  # noqa: N802
    registry = LLMProviderRegistry()
    registry.register_provider(inner, models="*")
    routing = ModelRouting(router, candidates)
    registry.configure(alternates=routing.alternates, order=routing.order)
    return registry


class _Inner(Lifecycle):
    kind = "openai"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stopped = False

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"model": kwargs["model"]}

    def stop(self) -> None:
        self.stopped = True


class _Pick:
    """A router that returns one fixed name and notes the thread it ran on."""

    def __init__(self, name: str) -> None:
        self.name, self.thread, self.seen = name, None, None

    def route(self, request: RouteRequest, candidates: Any) -> str:
        self.thread, self.seen = threading.current_thread(), request
        return self.name


async def test_a_call_goes_to_the_model_the_router_picks() -> None:
    # Kills: a router whose choice is ignored, or one that runs its (possibly blocking) scoring on the event loop.
    inner, router = _Inner(), _Pick("gpt-4o")
    out = await RoutedProvider(inner, router, _CANDIDATES).achat_completion(model="gemma4", messages=_IMAGE, tools=[1])
    assert out == {"model": "gpt-4o"} and inner.calls[0]["model"] == "gpt-4o"
    assert router.thread is not threading.main_thread()
    assert router.seen.model == "gemma4" and router.seen.tools and router.seen.modalities == {"text", "image"}
    assert router.seen.prompt == "what is this"


async def test_a_choice_that_is_the_asked_model_leaves_the_call_alone_and_a_stranger_is_refused() -> None:
    inner = _Inner()
    same = RoutedProvider(inner, _Pick("gemma4"), _CANDIDATES)
    await same.achat_completion(model="gemma4", messages=[])
    assert inner.calls == [{"model": "gemma4", "messages": []}]
    with pytest.raises(RoutingError, match="not a served model"):
        await RoutedProvider(inner, _Pick("mystery"), _CANDIDATES).achat_completion(model="gemma4", messages=[])
    outside = RoutedProvider(inner, _Pick("other"), _CANDIDATES)  # the model asked is not served: pass-through
    assert (await outside.achat_completion(model="other", messages=[])) == {"model": "other"}
    outside.stop()
    assert inner.stopped and outside.kind == "openai"


def test_modalities_are_read_from_the_content_parts() -> None:
    assert modalities_of([{"content": "hi"}, {"content": None}]) == {"text"}
    assert modalities_of(_IMAGE) == {"text", "image"}


def _request(text: str = "hi", *, tools: bool = False, messages: Any = None) -> RouteRequest:
    msgs = messages if messages is not None else [{"role": "user", "content": text}]
    return RouteRequest(model="gemma4", messages=msgs, tools=tools, modalities=modalities_of(msgs))


def test_the_rules_router_takes_the_first_matching_rule_by_hint_or_model() -> None:
    router = RulesRouter.from_spec(
        {
            "rules": [
                {"when": {"modalities": ["image"]}, "use": "vision"},
                {"when": {"tools": True, "min_prompt_chars": 5}, "use": "gemma4"},
                {"when": {"max_prompt_chars": 3}, "use": "Cheap"},
            ],
            "default": "strong",
        }
    )
    assert router.route(_request(messages=_IMAGE), _CANDIDATES) == "gpt-4o"  # a hint
    assert router.route(_request("long prompt", tools=True), _CANDIDATES) == "gemma4"  # a model name
    assert router.route(_request("hi"), _CANDIDATES) == "gemma4"  # hints match without case
    assert router.route(_request("a longer one"), _CANDIDATES) == "gpt-4o"  # the default
    assert RulesRouter.from_spec({}).route(_request(), _CANDIDATES) == "gemma4"  # no rule, no default: as asked
    with pytest.raises(RoutingError, match="'nope'.*On offer"):
        RulesRouter.from_spec({"default": "nope"}).route(_request(), _CANDIDATES)


def test_a_router_binding_is_built_from_the_registry_and_its_params_are_checked() -> None:
    assert isinstance(build_router({"type": "rules", "params": {"default": "cheap"}}), RulesRouter)
    with pytest.raises(ValueError, match="no model_router plugin named 'nope'.*rules"):
        build_router({"type": "nope"})
    with pytest.raises(ValueError, match=r"models\.router: needs a `type`"):
        build_router({})
    with pytest.raises(ValueError, match=r"models\.router\.params"):
        build_router({"type": "rules", "params": {"rules": [{"when": {}}]}})


def _leaf(**extra: Any) -> dict[str, Any]:
    return {
        "api_base": "http://gw/v1",
        "served": [
            {"model": "gemma4", "alias": "gemma-worker", "hints": ["cheap"]},
            {"model": "gpt-4o", "alias": "gpt-4o", "hints": ["strong"]},
        ],
        **extra,
    }


def test_a_provider_is_wrapped_only_when_an_infra_declares_a_router() -> None:
    inner = _Inner()
    assert routed_provider(inner, {"gw": _leaf()}) is inner and routed_provider(inner, None) is inner
    router = {"type": "rules", "params": {"default": "cheap"}}
    wrapped = routed_provider(inner, {"gw": _leaf(router=router), "b": _leaf(router=dict(router))})
    assert isinstance(wrapped, LLMProviderRegistry) and wrapped.routing is not None
    candidates = wrapped.routing.candidates
    assert [(c.model, c.hints, c.leaf) for c in candidates][:2] == [
        ("gemma4", ("cheap",), "gw"),
        ("gpt-4o", ("strong",), "gw"),
    ]
    assert candidates[0].info is not None and candidates[0].info.context_window == 262144
    with pytest.raises(ValueError, match="declare different models.router"):
        routed_provider(inner, {"gw": _leaf(router=router), "b": _leaf(router={"type": "rules"})})
    with pytest.raises(ValueError, match="nothing to route between"):
        routed_provider(inner, {"gw": {"api_base": "http://gw/v1", "router": router}})


def test_every_served_model_of_a_routed_leaf_is_claimed_by_its_provider() -> None:
    # Kills: a router that picks a served model no provider owns, because the agent never named it.
    manifest = {"spec": {"models": [{"id": "main", "model": "gemma4"}]}}
    leaves = {"gw": _leaf(router={"type": "rules"})}
    (spec,) = iter_model_provider_specs(manifest, llm_proxy=leaves["gw"], llm_proxies=leaves)
    assert {"gemma4", "gpt-4o"} <= set(spec["models"])
    plain = {"gw": _leaf()}
    (spec,) = iter_model_provider_specs(manifest, llm_proxy=plain["gw"], llm_proxies=plain)
    assert "gpt-4o" not in spec["models"]


@pytest.fixture
def chat_endpoint():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    bodies: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = json.dumps(
                {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *_args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1", bodies
    finally:
        server.shutdown()
        server.server_close()


async def test_a_routed_call_reaches_the_endpoint_under_the_alias_of_the_model_picked(chat_endpoint) -> None:
    # Kills: a router that works against a fake provider but not through the real provider stack and its aliases.
    from mas.library.standard.lib.llm.providers import llm_provider_from_infra

    base, bodies = chat_endpoint
    leaf = _leaf(
        api_base=base,
        api_key={"secret": {"name": "mas_test_no_key", "optional": True}},
        mappings={"gemma4": "gemma-worker"},
        router={"type": "rules", "params": {"rules": [{"when": {"tools": True}, "use": "strong"}]}},
    )
    manifest = {"spec": {"models": [{"id": "main", "model": "gemma4"}]}}
    provider = llm_provider_from_infra(leaf, llm_proxies={"gw": leaf}, manifest=manifest)
    assert isinstance(provider, LLMProviderRegistry) and provider.routing is not None
    await provider.achat_completion(model="gemma-worker", messages=[{"role": "user", "content": "hi"}])
    tool = {"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}
    await provider.achat_completion(model="gemma-worker", messages=[{"role": "user", "content": "hi"}], tools=[tool])
    assert [b["model"] for b in bodies] == ["gemma-worker", "gpt-4o"]


async def test_the_response_cache_keys_on_the_model_asked_not_the_one_picked(tmp_path) -> None:
    # Kills: a select stage above the cache (or a key with the routed model), which would miss every hit.
    from mas.library.standard.lib.llm.providers import wrap_llm_provider_cache

    class _Chat(_Inner):
        async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs)
            return {"role": "assistant", "content": "ok", "model": kwargs["model"]}

    inner, router = _Chat(), _Pick("gpt-4o")
    routed = wrap_llm_provider_cache(
        RoutedProvider(inner, router, _CANDIDATES), cache_path=tmp_path / "c.json", cache_read=True, cache_write=True
    )
    first = await routed.achat_completion(model="gemma4", messages=[{"role": "user", "content": "hi"}])
    again = await routed.achat_completion(model="gemma4", messages=[{"role": "user", "content": "hi"}])
    assert first["model"] == "gpt-4o" and again["model"] == "gpt-4o"
    assert len(inner.calls) == 1 and again.get("_mas_cache_status")
    keys = list(json.loads((tmp_path / "c.json").read_text()))
    assert len(keys) == 1


def test_order_puts_the_routes_of_the_chosen_model_first_and_keeps_the_rest_in_order() -> None:
    from mas.runtime.contracts.route_table import Route

    routes = [Route("llm", "cheap", "p1"), Route("llm", "strong", "p2"), Route("llm", "strong", "p3")]
    router = RulesRouter.from_spec({"default": "strong"})
    ordered = router.order(RouteRequest(model="cheap"), routes)
    assert [r.provider for r in ordered] == ["p2", "p3", "p1"]
    assert [r.provider for r in router.order(RouteRequest(model="cheap"), routes[:1])] == ["p1"]
