#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The standard ``model_catalog`` plugin: a versioned per-model capability catalog read from YAML.

Community tables (LiteLLM, OpenRouter, …) are listed as sources, not vendored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

import yaml
from mas.runtime.contracts.model_catalog import CAPABILITIES, CatalogRowInvalid, ModelInfo, ModelSetting, UnknownModel

logger = logging.getLogger(__name__)

_CATALOG_PATH = Path(__file__).resolve().parent / "data" / "llm-model-catalog.yaml"


@dataclass(frozen=True)
class ModelCatalog:
    """The ``standard`` model catalog: the packaged YAML, plus the documents a library or a lab adds."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "extra": {"type": "array", "items": {"type": "string"}, "description": "catalog documents to add"},
            "strict": {"type": "boolean", "description": "an unknown model raises UnknownModel instead of None"},
        },
        "examples": [{}],
    }
    capabilities: ClassVar[frozenset[str]] = CAPABILITIES

    version: str
    sources: tuple[dict[str, Any], ...]
    models: dict[str, ModelInfo]
    _alias_index: dict[str, str] = field(default_factory=dict)
    strict: bool = False

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> ModelCatalog:
        """The packaged catalog, then each ``extra`` document (paths are resolved by the caller, none is searched)."""
        base = load_model_catalog()
        catalog = cls(base.version, base.sources, base.models, base._alias_index, strict=bool(params.get("strict")))
        for path in params.get("extra") or ():
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            catalog.extend(data, source=str(path))
        return catalog

    def _find(self, model: str | None, models: dict[str, ModelInfo], index: dict[str, str]) -> ModelInfo | None:
        name = str(model or "").strip()
        if not name:
            return None
        if name in models:
            return models[name]
        for candidate in (name, name.split("/")[-1], _base_model_id(name)):
            mapped = index.get(candidate)
            if mapped:
                return models.get(mapped)
            if candidate in models:
                return models[candidate]
        lowered = name.lower()  # a repo id is written with its own case (`google/gemma-4-26B-A4B-it`), served in any
        for known, info in models.items():
            if lowered == known.lower() or lowered in (alias.lower() for alias in info.aliases):
                return info
        return None

    def info(self, model: str | None) -> ModelInfo | None:
        found = self._find(model, self.models, self._alias_index)
        if found is None and self.strict and str(model or "").strip():
            raise UnknownModel(str(model))
        return found

    def canonical(self, *names: str | None) -> str:
        """The catalog id of a model: its identity, whatever alias or infra name reached it.

        Three names exist for one model: the alias a spec asks for, the canonical id of this catalog, and the
        name the infra calls its endpoint with (``azure/...``, ``bedrock/...``). The first name the catalog knows
        gives the id; give the requested name first, then the infra name. A model the catalog does not know keeps
        the first non-empty name.
        """
        for name in names:
            found = self._find(name, self.models, self._alias_index)
            if found is not None:
                return found.name
        return next((str(n).strip() for n in names if n and str(n).strip()), "")

    def alias(self, alias: str, model: str, *, context_window: int | None = None) -> bool:
        """Make ``alias`` (a name an infra serves a model by) resolve to ``model``'s catalog entry.

        With ``context_window`` the alias gets its own copy of the entry with that window: the window this
        deployment serves the model with, which can be smaller than the catalog's. False when ``model`` is not in
        the catalog. A name the catalog already knows keeps its own entry.
        """
        found = self._find(model, self.models, self._alias_index)
        name = str(alias or "").strip()
        if found is None or not name or name in self.models:
            return found is not None
        if context_window:
            self.models[name] = replace(found, name=name, aliases=(), context_window=int(context_window))
        else:
            self._alias_index[name] = found.name
        return True

    def extend(self, document: Mapping[str, Any], *, source: str = "") -> tuple[str, ...]:
        """Add the models of another ``LlmModelCatalog`` document (a library's, a lab's); returns their ids.

        An entry with the id of a known model replaces it. ``extends`` names a model of this catalog (or an earlier
        entry of the document) to start from, which is how a fine-tune is described: its own name, its base's
        facts, and only what differs. A base the catalog does not know raises :class:`CatalogRowInvalid` naming
        *source*, and nothing of the document is added.
        """
        raw_models = ((document or {}).get("spec") or {}).get("models") or {}
        models, index = dict(self.models), dict(self._alias_index)
        added: list[str] = []
        for name, raw in raw_models.items() if isinstance(raw_models, dict) else ():
            if not isinstance(raw, dict):
                continue
            info = _parse_model(str(name), raw)
            if raw.get("extends"):
                base = self._find(str(raw["extends"]), models, index)
                if base is None:
                    raise CatalogRowInvalid(
                        str(name),
                        "extends",
                        f"{source or 'catalog'}: model {name!r} extends {raw['extends']!r}, which is unknown",
                    )
                info = _extend(base, info)
            if info.name in models and source:
                logger.info("model %r from %s replaces the catalog entry of that name", info.name, source)
            models[info.name] = info
            for alias in (info.name, *info.aliases):
                index[alias] = info.name
            added.append(info.name)
        self.models.update(models)
        self._alias_index.update(index)
        return tuple(added)

    def digest(self) -> str:
        """Hash of the version and of every row, in sorted order: the same in every process."""
        rows = {name: asdict(info) for name, info in sorted(self.models.items())}
        blob = json.dumps(
            {"version": self.version, "models": rows, "aliases": dict(sorted(self._alias_index.items()))},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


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
    catalog.extend(data, source=str(target))
    return catalog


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

    from mas.library.standard.lib.llm.discovery import (
        discovered_models,
        is_wildcard_allowed,
        resolve_discovered_model,
    )

    if is_wildcard_allowed(allowed):
        current = resolve_discovered_model(current, discovered_models(str(infra_spec.get("api_base") or "")))
    return current
