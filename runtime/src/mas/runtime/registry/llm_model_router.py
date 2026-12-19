#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model routing in front of the LLM provider: ``models.router`` of an infra, applied to each call.

The router (a ``model_router`` plugin) names the served model; the provider behind it is unchanged. A call whose
choice is the model it asked for goes out untouched.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from mas.runtime.contracts.content_types import media_parts, part_modality
from mas.runtime.contracts.model_router import (
    PLUGIN_TYPE,
    ModelRouter,
    RouteCandidate,
    RouteRequest,
    RoutingError,
)
from mas.runtime.layers.lifecycle import Lifecycle

logger = logging.getLogger(__name__)


def modalities_of(messages: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """``text`` plus the modality of every media part the *messages* carry (``image``, ``pdf``, ...)."""
    found = {"text"}
    for message in messages:
        found.update(part_modality(part) for part in media_parts(message.get("content")))
    return frozenset(found)


def build_router(spec: Mapping[str, Any], *, where: str = "models.router") -> ModelRouter:
    """The ``model_router`` plugin a ``{type, params}`` binding names, built from its params."""
    from jsonschema import ValidationError, validate
    from mas.runtime.registry import PluginUnavailable, get_registry

    name = str(spec.get("type") or "").strip()
    if not name:
        raise ValueError(f"{where}: needs a `type`, the name of a model_router plugin")
    registry = get_registry()
    info = registry.resolve_by_type(PLUGIN_TYPE, name)
    if info is None:
        known = sorted({e.urn for e in registry._entries_for_type(PLUGIN_TYPE)})
        raise ValueError(f"{where}: no model_router plugin named {name!r}. Installed: {', '.join(known) or 'none'}")
    try:
        cls = info.load_class()
    except (PluginUnavailable, ImportError) as exc:
        raise ValueError(f"{where}: the model_router plugin {name!r} cannot be loaded: {exc}") from exc
    params = dict(spec.get("params") or {})
    try:
        validate(params, dict(cls.PARAMS_SCHEMA))
    except ValidationError as exc:
        raise ValueError(f"{where}.params: {exc.message}") from exc
    return cls.from_spec(params)


class RoutedProvider(Lifecycle):
    """An LLM provider whose every call goes to the model a router picks.

    The engine sends the name its endpoint knows (a served row's alias). The router works with real model names
    and the call goes out under the alias of the one it picks.
    """

    def __init__(self, inner: Any, router: ModelRouter, candidates: Sequence[RouteCandidate]) -> None:
        self.inner = inner
        self.router = router
        self.candidates = tuple(candidates)
        self._by_name = {name: c for c in self.candidates for name in (c.alias, c.model) if name}

    @property
    def kind(self) -> str:
        return str(getattr(self.inner, "kind", "") or "")

    def stop(self) -> None:
        from mas.runtime.layers.lifecycle import call_stop

        call_stop(self.inner)

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        asked = str(kwargs.get("model") or "")
        messages = list(kwargs.get("messages") or ())
        known = self._by_name.get(asked)
        request = RouteRequest(
            model=known.model if known else asked,
            messages=tuple(messages),
            tools=bool(kwargs.get("tools")),
            modalities=modalities_of(messages),
        )
        chosen = str(await asyncio.to_thread(self.router.route, request, self.candidates) or "")
        picked = self._by_name.get(chosen)
        if picked is None and chosen != request.model:
            offered = ", ".join(sorted({c.model for c in self.candidates}))
            raise RoutingError(f"the router chose {chosen!r}, which is not a served model ({offered})")
        if picked is not None and picked is not known:
            send = picked.alias or picked.model
            logger.info("model router sent a call for %r to %r", asked, send)
            kwargs["model"] = send
        return await self.inner.achat_completion(**kwargs)
