#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Versioned per-model LLM capability catalog.

The YAML is the data we would extract into a standalone library. Community
tables (LiteLLM, OpenRouter, …) are listed as sources, not vendored.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

_CATALOG_PATH = Path(__file__).resolve().parents[1] / "spec" / "llm-model-catalog.yaml"
# Known models must advertise these; omitting one means unsupported.
_GATED_SETTINGS = frozenset(
    {
        "reasoning.effort",
        "reasoning.mode",
        "reasoning.exclude",
        "reasoning.budget_tokens",
        "think",
        "include",
    }
)


@dataclass(frozen=True)
class ModelSetting:
    supported: bool = True
    minimum: float | None = None
    maximum: float | None = None
    default: Any = None
    enum: tuple[Any, ...] | None = None

    def clamp(self, value: Any) -> Any:
        """Bound a numeric spec value to catalog min/max. Enum is documentation only."""
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return value
        out = float(value)
        if self.minimum is not None:
            out = max(out, self.minimum)
        if self.maximum is not None:
            out = min(out, self.maximum)
        return int(out) if isinstance(value, int) else out


@dataclass(frozen=True)
class ModelInfo:
    name: str
    aliases: tuple[str, ...] = ()
    context_window: int | None = None
    max_output_tokens: int | None = None
    max_thinking_tokens: int | None = None
    thinking_mode: str | None = None
    apis: tuple[str, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, ModelSetting] = field(default_factory=dict)
    pricing: dict[str, Any] = field(default_factory=dict)
    modalities: dict[str, tuple[str, ...]] | None = None

    def setting(self, name: str) -> ModelSetting | None:
        return self.settings.get(name)

    def supports(self, name: str) -> bool:
        spec = self.settings.get(name)
        if spec is not None:
            return spec.supported
        if name in _GATED_SETTINGS:
            return False
        return True

    def clamp(self, name: str, value: Any) -> Any:
        spec = self.settings.get(name)
        if spec is None:
            return value
        return spec.clamp(value)


@dataclass(frozen=True)
class ModelCatalog:
    version: str
    sources: tuple[dict[str, Any], ...]
    models: dict[str, ModelInfo]
    _alias_index: dict[str, str] = field(default_factory=dict)

    def get(self, model: str | None) -> ModelInfo | None:
        name = str(model or "").strip()
        if not name:
            return None
        if name in self.models:
            return self.models[name]
        for candidate in (name, name.split("/")[-1], _base_model_id(name)):
            mapped = self._alias_index.get(candidate)
            if mapped:
                return self.models.get(mapped)
            if candidate in self.models:
                return self.models[candidate]
        lowered = name.lower()  # a repo id is written with its own case (`google/gemma-4-26B-A4B-it`), served in any
        for known, info in self.models.items():
            if lowered == known.lower() or lowered in (alias.lower() for alias in info.aliases):
                return info
        return None

    def add_alias(self, alias: str, model: str, *, context_window: int | None = None) -> bool:
        """Make ``alias`` (a name an infra serves a model by) resolve to ``model``'s catalog entry.

        With ``context_window`` the alias gets its own copy of the entry with that window: the window this
        deployment serves the model with, which can be smaller than the catalog's. False when ``model`` is not in
        the catalog. A name the catalog already knows keeps its own entry.
        """
        info = self.get(model)
        name = str(alias or "").strip()
        if info is None or not name or name in self.models:
            return info is not None
        if context_window:
            self.models[name] = replace(info, name=name, aliases=(), context_window=int(context_window))
        else:
            self._alias_index[name] = info.name
        return True

    def add_fragment(self, data: Mapping[str, Any], *, source: str = "") -> list[str]:
        """Add the models of another ``LlmModelCatalog`` document (a library's, a lab's); returns their ids.

        An entry with the id of a known model replaces it. ``extends`` names a model of this catalog (or an earlier
        entry of the fragment) to start from, which is how a fine-tune is described: its own name, its base's
        facts, and only what differs. A base the catalog does not know is an error naming *source*.
        """
        raw_models = ((data or {}).get("spec") or {}).get("models") or {}
        added: list[str] = []
        for name, raw in raw_models.items() if isinstance(raw_models, dict) else ():
            if not isinstance(raw, dict):
                continue
            info = _parse_model(str(name), raw)
            if raw.get("extends"):
                base = self.get(str(raw["extends"]))
                if base is None:
                    raise ValueError(
                        f"{source or 'catalog'}: model {name!r} extends {raw['extends']!r}, which is unknown"
                    )
                info = _extend(base, info)
            if info.name in self.models and source:
                logger.info("model %r from %s replaces the catalog entry of that name", info.name, source)
            self.models[info.name] = info
            for alias in (info.name, *info.aliases):
                self._alias_index[alias] = info.name
            added.append(info.name)
        return added

    def accepts_modality(self, model: str | None, modality: str, direction: str = "input") -> bool:
        """Whether a model accepts ``modality`` on ``direction`` (input or output).

        Unknown models and known models with no ``modalities`` field return True:
        the catalog does not filter them. A listed field is membership in that list.
        """
        info = self.get(model)
        if info is None or info.modalities is None:
            return True
        accepted = info.modalities.get(direction) or ()
        return modality in accepted


_REGION_PREFIX = re.compile(r"^(?:us|eu|apac|jp|au|ca|global|us-gov)\.")
_VERSION_SUFFIX = re.compile(r"(?:-v\d+(?::\d+)?|@\d{8}|-\d{8})$")


def _base_model_id(name: str) -> str:
    """A hosted model id without its routing decorations.

    Cross-region inference profiles prefix a region (``us.``) and versioned ids end in ``-v1:0``,
    ``@20250101`` or ``-20250101``; none of these name a different model.
    """
    base = _REGION_PREFIX.sub("", name.split("/")[-1])
    while (stripped := _VERSION_SUFFIX.sub("", base)) != base:  # ``-20251001-v1:0`` is two suffixes
        base = stripped
    return base


def _parse_modalities(raw: Any) -> dict[str, tuple[str, ...]] | None:
    if not isinstance(raw, dict):
        return None
    parsed: dict[str, tuple[str, ...]] = {}
    for direction in ("input", "output"):
        values = raw.get(direction)
        if isinstance(values, list):
            parsed[direction] = tuple(str(item) for item in values)
        else:
            parsed[direction] = ()
    return parsed


def _parse_setting(raw: Any) -> ModelSetting:
    if not isinstance(raw, dict):
        return ModelSetting()
    enum = raw.get("enum")
    return ModelSetting(
        supported=raw.get("supported", True) is not False,
        minimum=float(raw["min"]) if raw.get("min") is not None else None,
        maximum=float(raw["max"]) if raw.get("max") is not None else None,
        default=raw.get("default"),
        enum=tuple(enum) if isinstance(enum, list) else None,
    )


def _parse_model(name: str, raw: dict[str, Any]) -> ModelInfo:
    aliases = tuple(str(a) for a in (raw.get("aliases") or []) if a)
    settings_raw = raw.get("settings") or {}
    settings = {
        str(key): _parse_setting(value)
        for key, value in settings_raw.items()
        if isinstance(value, dict) or value is not None
    }
    return ModelInfo(
        name=str(name),
        aliases=aliases,
        context_window=int(raw["context_window"]) if raw.get("context_window") else None,
        max_output_tokens=int(raw["max_output_tokens"]) if raw.get("max_output_tokens") else None,
        max_thinking_tokens=int(raw["max_thinking_tokens"]) if raw.get("max_thinking_tokens") is not None else None,
        thinking_mode=str(raw["thinking_mode"]) if raw.get("thinking_mode") else None,
        apis=tuple(str(a) for a in (raw.get("apis") or [])),
        defaults=dict(raw.get("defaults") or {}),
        settings=settings,
        pricing=dict(raw.get("pricing") or {}),
        modalities=_parse_modalities(raw["modalities"]) if "modalities" in raw else None,
    )


def _extend(base: ModelInfo, own: ModelInfo) -> ModelInfo:
    """*own* on top of *base*: what *own* states wins; maps (defaults, settings, pricing) merge key by key."""
    merged = replace(base, name=own.name, aliases=own.aliases)
    for field_name in ("context_window", "max_output_tokens", "max_thinking_tokens", "thinking_mode", "modalities"):
        if getattr(own, field_name) is not None:
            merged = replace(merged, **{field_name: getattr(own, field_name)})
    return replace(
        merged,
        apis=own.apis or base.apis,
        defaults={**base.defaults, **own.defaults},
        settings={**base.settings, **own.settings},
        pricing={**base.pricing, **own.pricing},
    )


def load_model_catalog(path: Path | None = None) -> ModelCatalog:
    target = path or _CATALOG_PATH
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    meta = data.get("metadata") or {}
    spec = data.get("spec") or {}
    catalog = ModelCatalog(
        version=str(meta.get("version") or ""),
        sources=tuple(s for s in (spec.get("sources") or []) if isinstance(s, dict)),
        models={},
        _alias_index={},
    )
    catalog.add_fragment(data, source=str(target))
    return catalog


@lru_cache(maxsize=1)
def default_model_catalog() -> ModelCatalog:
    return load_model_catalog()


def canonical_model_id(*names: str | None) -> str:
    """The catalog id of a model: its identity, whatever alias or infra name reached it.

    Three names exist for one model: the alias a spec asks for, the canonical id of this catalog, and the
    name the infra calls its endpoint with (``azure/...``, ``bedrock/...``). The first name the catalog knows
    gives the id; give the requested name first, then the infra name. A model the catalog does not know keeps
    the first non-empty name.
    """
    catalog = default_model_catalog()
    for name in names:
        info = catalog.get(name)
        if info is not None:
            return info.name
    return next((str(n).strip() for n in names if n and str(n).strip()), "")


def resolve_model_recursive(model_name: str | None, infra_spec: dict | None = None) -> str | None:
    """Recursively resolve a model name through infra manifest mappings.

    Supports mapping chains like:
      default -> haiku -> bedrock/anthropic.claude-haiku-4-5-20251001-v1:0

    After the chain, a spec whose ``models.allowed`` is ``"*"`` resolves a name that is not a discovered id to the
    one model its endpoint (``spec.api_base``) discovered, by the rule of ``infra_model_name``.

    Args:
        model_name: The requested model (e.g., "default", "haiku", "gpt-mini")
        infra_spec: The infra manifest spec dict (from LLMProxy.spec)

    Returns:
        The final resolved model name, or the original if no mapping found.

    Raises:
        ValueError: If a circular reference is detected in the mapping chain.
    """
    if not model_name:
        return model_name

    model_name = str(model_name).strip()
    if not infra_spec:
        return model_name

    # Get models.mappings from infra spec
    models_config = infra_spec.get("models") or {}
    mappings = models_config.get("mappings") or {}

    # Resolve the chain with cycle detection
    visited = set()
    current = model_name
    max_depth = 10  # Prevent infinite loops
    depth = 0

    while current in mappings and depth < max_depth:
        if current in visited:
            # Circular reference detected
            chain_str = " -> ".join(list(visited) + [current])
            raise ValueError(
                f"Circular model mapping detected: {chain_str}. Please check infra manifest models.mappings"
            )
        visited.add(current)
        current = str(mappings[current]).strip()
        depth += 1

    if depth >= max_depth:
        raise ValueError(f"Model mapping chain too deep (max {max_depth}). Possible circular reference in: {visited}")

    # Validate against allowed models if specified
    allowed = models_config.get("allowed") or []
    if allowed and current not in allowed:
        # Don't fail, just warn - the LLM provider will handle unknown models
        pass

    from mas.runtime.registry.llm_model_discovery import (
        discovered_models,
        is_wildcard_allowed,
        resolve_discovered_model,
    )

    if is_wildcard_allowed(allowed):
        current = resolve_discovered_model(current, discovered_models(str(infra_spec.get("api_base") or "")))
    return current
