#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""LLM-provider registry — model → protocol-plugin routing, matching tools.

Wire protocols (``openai`` now; ``bedrock`` later) are ``llm_provider`` plugins.
``spec.models[].kind`` claims which protocol owns which model name, the same
way ``spec.providers[].kind`` claims which plugin owns which tool name.

Cache is the ``llm_cache`` layer around the routed provider, not a protocol.
Offline CI replays a recorded live provider through ``llm_cache`` (``raise_on_miss``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from types import MappingProxyType
from typing import Any

from mas.runtime.contracts.llm_provider import adapt_llm_provider, require_achat_completion
from mas.runtime.contracts.route_table import Route
from mas.runtime.contracts.tool_semantics import existing_attr
from mas.runtime.layers.call import CALL, Call, announce, llm_payload, route_meta
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.layers.route_stage import RouteStage
from mas.runtime.reliability.classes import NoRoute, RouteFailed
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.runtime.secrets.url import origin_text, same_origin

logger = logging.getLogger(__name__)


def non_protocol_kinds() -> frozenset[str]:
    """Names that wrap a provider and are not a wire protocol: the layers that store llm responses. A library row
    declares them; the runtime lists no name."""
    from mas.runtime.layers.compose import layers_declaring

    return frozenset(name for name, _ in layers_declaring("stores_llm_responses"))


def leaf_api_base(leaf: dict[str, Any] | None) -> str:
    """The ``api_base`` a leaf names (its ``proxy`` block first), or ``""``."""
    raw = dict(leaf or {})
    proxy = raw.get("proxy") if isinstance(raw.get("proxy"), dict) else {}
    return str(proxy.get("api_base") or raw.get("api_base") or raw.get("url") or "").strip()


def default_secret_for(cls: Any, api_base: str) -> Any:
    """The class's ``default_secret`` when the leaf talks to the class's own default endpoint, else ``None``.

    The default secret is the key of the provider's public endpoint (``openai`` for ``api.openai.com``); it is
    never sent to another host. A leaf with no ``api_base`` uses the default endpoint. Any other host needs its
    own ``api_key``: a SecretRef, optional (``{secret: {name: NAME, optional: true}}``) for a server that may
    take none, in which case no auth header is sent while the secret is not set.
    """
    default = getattr(cls, "default_secret", None)
    if default is None:
        return None
    base = str(api_base or "").strip()
    if not base:
        return default
    default_base = str(getattr(cls, "default_api_base", "") or "").strip()
    if default_base and same_origin(base, default_base):
        return default
    return None


def provider_key_ref(api_key: Any, api_base: Any, cls: Any, *, field: str = "api_key") -> Any:
    """The SecretRef a client of provider class *cls* sends to *api_base*: the one default-key policy.

    An explicit *api_key* (a SecretRef) wins. Without one, the class's ``default_secret`` applies only when
    *api_base* is unset or the class's own default endpoint (:func:`default_secret_for`); any other host
    raises ``SecretRefError`` naming that origin (scheme, host, port) and the two ways to fix it. An LLM
    layer, a judge, an embedding or a dataset step that talks the provider's wire calls this.
    """
    from mas.runtime.secrets import SecretRef, SecretRefError
    from mas.runtime.secrets.ref import parse_secret_ref_optional

    ref = parse_secret_ref_optional(api_key, field=field)
    if ref is not None:
        return ref
    base = str(api_base or "").strip()
    default = default_secret_for(cls, base)
    if default is not None:
        return default if isinstance(default, SecretRef) else SecretRef(name=str(default))
    kind = str(getattr(cls, "kind", "") or getattr(cls, "provider_id", "") or getattr(cls, "__name__", "the"))
    remedy = (
        f"Set {field}: {{secret: NAME}} for that server's key, or "
        f"{field}: {{secret: {{name: NAME, optional: true}}}} for a server that takes none."
    )
    if getattr(cls, "default_secret", None) is None:
        raise SecretRefError(f"{field}: the {kind} provider has no default secret. {remedy}")
    raise SecretRefError(
        f"{field}: the call goes to {origin_text(base)}, which is not the default endpoint of the "
        f"{kind} provider, so its default secret is not sent there. {remedy}"
    )


def llm_provider_class(kind: str) -> type:
    """Resolve ``llm_provider`` plugin kind through the plugin URN registry."""
    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("llm_provider", kind)
    if info is None:
        raise KeyError(f"no llm_provider plugin registered for kind {kind!r}")
    return info.load_class()


def default_llm_provider_kind() -> str:
    from mas.runtime.registry import get_registry

    kind = get_registry().default_for("llm_provider")
    if not kind:
        raise ValueError("no llm_provider is the default: name spec.models[].kind, or install a library that sets one")
    return kind


def protocol_kind_from_infra(llm_proxy: dict[str, Any] | None) -> str:
    """Wire-protocol kind from resolved infra (never cache/mock)."""
    proxy = llm_proxy or {}
    kind = str(proxy.get("protocol") or "").strip()
    if kind.lower() in non_protocol_kinds():
        kind = ""
    if not kind:
        fallback = str(proxy.get("provider") or "").strip()
        if fallback.lower() not in non_protocol_kinds():
            kind = fallback
    return kind or default_llm_provider_kind()


def instantiate_llm_provider(
    kind: str,
    spec: dict[str, Any] | None = None,
) -> Any:
    """Instantiate an LLM provider plugin by kind (``from_provider_spec`` first)."""
    cls = llm_provider_class(kind)
    require_achat_completion(cls, name=kind)
    payload = dict(spec or {})
    if payload.get("api_key") is None or payload.get("api_key") == "":
        default = default_secret_for(cls, leaf_api_base(payload))
        if default is not None:
            payload["api_key"] = default
    if payload.get("secret_resolver") is None:
        from mas.runtime.secrets import current_resolver

        payload["secret_resolver"] = current_resolver()
    for name in ("from_provider_spec", "from_infra_spec"):
        factory = getattr(cls, name, None)
        if callable(factory):
            return adapt_llm_provider(factory(payload), name=kind)
    return adapt_llm_provider(cls(), name=kind)


def route_table_plugin() -> Any:
    """The ``route_table`` plugin the library sets as the default, built with its default params."""
    from mas.runtime.registry import get_registry

    kind = get_registry().default_for("route_table")
    if not kind:
        raise ValueError("no route_table is the default: install a library that sets one")
    info = get_registry().resolve_by_type("route_table", kind)
    if info is None:
        raise KeyError(f"no route_table plugin registered for kind {kind!r}")
    return info.load_class().from_spec({})


#: A route whose provider id is ``<provider>>model``: the provider of the first part, the call sent under that model.
VIA = ">"


def via(provider: str, model: str) -> str:
    """The id of the route that sends a call to *provider* under another model name (a failover to that model)."""
    return f"{provider}{VIA}{model}"


class _RouteLeaves(Mapping):
    """The stacks of the routes of one registry: the provider of a route id, and the model it sends the call under."""

    def __init__(self, ids: Mapping[str, Any]) -> None:
        self._ids = ids

    def __getitem__(self, key: tuple[str, str]) -> Any:
        provider, found, model = key[1].partition(VIA)
        return _ProviderLeaf(self._ids[provider], model if found else "")

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return (("llm", pid) for pid in self._ids)

    def __len__(self) -> int:
        return len(self._ids)


class _ProviderLeaf:
    """One provider as the leaf of a route: the call in flight goes to it, under the model the route says."""

    def __init__(self, provider: Any, model: str) -> None:
        self.provider, self.model = provider, model

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        payload = llm_payload()
        if payload is None:
            raise RuntimeError("a route ran without an LLM call in flight")
        arguments = {k: v for k, v in payload.items() if k != "_result"}
        if self.model:
            arguments["model"] = self.model
        payload["_result"] = await self.provider.achat_completion(**arguments)
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="STOP", text="")


#: For a model asked, ``(its real name, [(model, the name a route sends the call under), ...])`` of the other models.
Alternates = Callable[[str], tuple[str, Sequence[tuple[str, str]]]]


class _Routes:
    """The route index of a registry: its table, a name no route serves going to the only provider there is, and the
    other models of ``alternates`` after the routes of the model asked (the routes a model router picks between and a
    ``fallback`` layer goes on to)."""

    def __init__(self, index: Any, only: str, alternates: Alternates | None) -> None:
        self._index, self._only, self._alternates = index, only, alternates
        self.version = index.version

    def names(self, kind: str) -> tuple[str, ...]:
        return self._index.names(kind)

    def _of(self, name: str) -> tuple[Route, ...]:
        routes = self._index.resolve("llm", name)
        return routes or ((Route("llm", name, self._only),) if self._only else ())

    def resolve(self, kind: str, name: str) -> tuple[Route, ...]:
        if kind != "llm" or self._alternates is None:
            return self._of(name) if kind == "llm" else self._index.resolve(kind, name)
        real, others = self._alternates(name)
        out = [replace(route, name=real) for route in self._of(name)]
        for model, sent in others:
            out.extend(replace(route, name=model, provider=via(route.provider, sent)) for route in self._of(sent))
        return tuple(out)


class LLMProviderRegistry(Lifecycle):
    """Registry mapping model names to the protocol plugin that owns them.

    Same calling shape as :class:`ToolProviderRegistry`: register plugins, then ``achat_completion(model=...)`` sends
    the call through a route stage: the routes of the model are the ``route_table`` of the plugins' claims (``models:
    "*"`` is the default owner for any name that was not claimed explicitly), and a ``fallback`` layer above the call
    (a ``per: all`` step of the infra pipeline) moves it on to the next route when one fails. Without one, the call
    goes to the best route and its failure is the failure of the call, as it was raised.

    ``alternates`` names, for a model, the other models whose routes come after its own (the served models of a model
    router, in the order to fail over); ``order`` ranks the routes of a call (a model router's choice).
    """

    def __init__(
        self,
        *,
        alternates: Alternates | None = None,
        order: Callable[[InvokeEngineIo, Sequence[Route]], Any] | None = None,
    ) -> None:
        self._bindings: list[tuple[Any, str | tuple[str, ...]]] = []
        self._index: Any | None = None
        self._ids: dict[str, Any] = {}
        self._alternates, self._order = alternates, order
        self._stage: RouteStage | None = None
        self._watch: tuple[Callable[[], Any], Callable[[], Sequence[Any]]] | None = None
        self._built_for: Any = None
        self.routing: Any = None  # what the host that configured the model router says about it (inspection only)

    def configure(
        self,
        *,
        alternates: Alternates | None = None,
        order: Callable[[InvokeEngineIo, Sequence[Route]], Any] | None = None,
    ) -> None:
        """Give the registry its model router's hooks (see the class)."""
        self._alternates, self._order, self._stage = alternates, order, None

    def register_provider(
        self,
        provider: Any,
        *,
        models: str | tuple[str, ...] | list[str] = "*",
    ) -> None:
        provider = adapt_llm_provider(provider, name=type(provider).__name__)
        claim: str | tuple[str, ...]
        if models == "*" or models is None:
            claim = "*"
        elif isinstance(models, str):
            claim = (models,)
        else:
            claim = tuple(str(n) for n in models if n)
        self._bindings.append((provider, claim))
        self._index = None
        self._stage = None

    def watch_claims(self, state: Callable[[], Any], claims: Callable[[], Sequence[Any]]) -> None:
        """Keep the route table in step with what discovery learns.

        *state* is a cheap token of what the claims depend on (what the endpoints reported); when it differs from the
        one the table was built from, the next call asks *claims* for the claim of each registered provider (in
        registration order: ``"*"``, a name or names) and swaps in a table built from them. The table of a call in
        flight stays the one it read."""
        self._watch = (state, claims)
        self._built_for = state()

    def refresh_routes(self) -> None:
        """Build the route table again from the current claims and swap it in whole.

        A table that cannot be built (two providers now claim one name at one priority, claims that cannot be read) is
        logged and the previous one keeps serving, so a discovery that went wrong never takes the registry down."""
        from mas.runtime.contracts.route_table import RouteConflict

        if self._index is None:
            self.initialize()
        token = self._watch[0]() if self._watch is not None else None
        try:
            claims = [claim for _, claim in self._bindings]
            if self._watch is not None:
                fresh = list(self._watch[1]())
                if len(fresh) == len(claims):
                    claims = [self._claim_of(c) for c in fresh]
            index = self._build(claims)
        except (RouteConflict, ValueError, KeyError) as exc:
            logger.warning("route table not refreshed, the previous one stays: %s", exc)
        else:
            self._index = index  # one assignment: a call reads the whole old table or the whole new one
            self._bindings = [(p, c) for (p, _), c in zip(self._bindings, claims, strict=True)]
        self._built_for = token

    @staticmethod
    def _claim_of(models: Any) -> str | tuple[str, ...]:
        if models == "*" or models is None:
            return "*"
        if isinstance(models, str):
            return (models,)
        return tuple(str(n) for n in models if n)

    def _build(self, claims: Sequence[str | tuple[str, ...]]) -> Any:
        from mas.runtime.contracts.provider_directory import Listing
        from mas.runtime.contracts.route_table import WILDCARD

        return route_table_plugin().build(
            Listing(pid, "llm", (WILDCARD,), claim="discovered") if claim == "*" else Listing(pid, "llm", claim)
            for pid, claim in zip(self._ids, claims, strict=True)
        )

    def initialize(self) -> None:
        if self._index is not None:
            return
        kinds = [type(provider).__name__ for provider, _ in self._bindings]
        ids = [f"{k}#{i}" if kinds.count(k) > 1 else k for i, k in enumerate(kinds)]
        self._ids = {pid: provider for pid, (provider, _) in zip(ids, self._bindings, strict=True)}
        self._index = self._build([claim for _, claim in self._bindings])

    def _routes(self) -> _Routes:
        if self._index is None:
            self.initialize()
        elif self._watch is not None and self._watch[0]() != self._built_for:
            self.refresh_routes()
        only = next(iter(self._ids)) if len(self._ids) == 1 else ""
        return _Routes(self._index, only, self._alternates)

    def provider_for(self, model: str) -> Any:
        """The provider of the best route of *model* (a lookup: a call is sent through the route stage)."""
        routes = self._routes().resolve("llm", str(model or "").strip())
        if routes:
            return self._ids[routes[0].provider.partition(VIA)[0]]
        raise KeyError(f"no llm_provider plugin owns model {model!r}")

    def providers(self) -> list[Any]:
        return [binding[0] for binding in self._bindings]

    def stop(self) -> None:
        from mas.runtime.layers.lifecycle import call_stop

        for provider in self.providers():
            call_stop(provider)

    @property
    def kind(self) -> str:
        if self._index is None:
            self.initialize()
        wild = self._index.resolve("llm", "") if self._bindings else ()
        inner = self._ids[wild[0].provider] if wild else (self._bindings[0][0] if self._bindings else None)
        return str(existing_attr(inner, "kind") or existing_attr(inner, "provider_id") or "")

    def _route_stage(self) -> RouteStage:
        if self._stage is None:
            if self._index is None:
                self.initialize()
            self._stage = RouteStage(self._routes, _RouteLeaves(self._ids), order=self._order)
        return self._stage

    async def achat_completion(self, *, model: str, **kwargs: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, **kwargs}
        stage = self._route_stage()
        meta = route_meta()  # set by a ``fallback`` layer above: it wants the failure of a route, typed
        token = announce(Call("llm", payload, f"llm:{model}", meta=MappingProxyType(dict(meta or {}))))
        try:
            await stage.ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL"))
        except RouteFailed as failed:
            if meta is not None:
                raise
            raise (failed.__cause__ or failed.cause) from None  # the failure as the provider raised it
        except NoRoute:
            if meta is not None:
                raise
            raise KeyError(f"no llm_provider plugin owns model {model!r}") from None
        finally:
            CALL.reset(token)
        return payload["_result"]
