#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``models.router`` of an infra: build its ``model_router`` plugin. The call-time stage is ``layers/select.py``."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from mas.runtime.contracts.content_types import media_parts, part_modality
from mas.runtime.contracts.model_router import PLUGIN_TYPE, ModelRouter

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
