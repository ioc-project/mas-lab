#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of the model catalog: what is known of a model (window, price, modalities, settings).

The facts change weekly and are data, so the catalog is a ``model_catalog`` plugin; the runtime reads it through
:func:`current_catalog` and knows no file. With no plugin installed the answer is :class:`NullCatalog`: every model
is unknown, and unknown means *no filter*, never a guess.

A catalog is pure data. It reads no environment variable and opens no connection; what an endpoint serves is asked
of the endpoint by an ``llm_provider`` (``model_listing``), not of the catalog. ``capabilities`` says which facts it
holds (``windows``, ``prices``, ``cache_markers``, ``modalities``); a fact it does not hold is ``None`` or empty in
what it answers. ``PARAMS_SCHEMA`` is the JSON Schema of the plugin's params.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, ClassVar, Protocol, runtime_checkable

PLUGIN_TYPE = "model_catalog"

CAPABILITIES = frozenset({"windows", "prices", "cache_markers", "modalities"})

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


class CatalogRowInvalid(ValueError):
    """A model row cannot be added: *field* of *model* is wrong. The catalog is unchanged."""

    def __init__(self, model: str, field: str, detail: str = "") -> None:
        self.model = model
        self.field = field
        super().__init__(detail or f"model {model!r}: invalid {field}")


class UnknownModel(KeyError):
    """The catalog does not know the model (a catalog built with ``strict: true`` raises it, others answer ``None``)."""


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


@runtime_checkable
class ModelCatalogContract(Protocol):
    """What the runtime and the libraries ask of a model catalog."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    capabilities: frozenset[str]

    def info(self, model: str | None) -> ModelInfo | None:
        """The facts of *model*, whatever alias reached it; ``None`` when unknown (never raises, unless ``strict``)."""

    def canonical(self, *names: str | None) -> str:
        """The id of the model the first name known stands for; else the first non-empty name. Idempotent."""

    def alias(self, alias: str, model: str, *, context_window: int | None = None) -> bool:
        """Make *alias* (a name an infra serves the model by) resolve to *model*'s entry; False if unknown."""

    def extend(self, document: Mapping[str, Any], *, source: str = "") -> tuple[str, ...]:
        """Add the rows of a library's or a lab's catalog document; their ids. Atomic: a bad row adds nothing."""

    def digest(self) -> str:
        """A hash of the facts held, the same in every process: a run resumed on another catalog is told apart."""


class NullCatalog:
    """The catalog when none is installed: nothing is known, so nothing is filtered."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object", "additionalProperties": False}
    capabilities: frozenset[str] = frozenset()

    def info(self, model: str | None) -> ModelInfo | None:
        return None

    def canonical(self, *names: str | None) -> str:
        return next((str(n).strip() for n in names if n and str(n).strip()), "")

    def alias(self, alias: str, model: str, *, context_window: int | None = None) -> bool:
        return False

    def extend(self, document: Mapping[str, Any], *, source: str = "") -> tuple[str, ...]:
        return ()

    def digest(self) -> str:
        return ""


@lru_cache(maxsize=1)
def current_catalog() -> ModelCatalogContract:
    """The catalog of this process: the registry's default ``model_catalog`` plugin, built once with no params."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    name = registry.default_for(PLUGIN_TYPE)
    variant = registry.resolve_by_type(PLUGIN_TYPE, name) if name else None
    if variant is None:
        return NullCatalog()
    return variant.load_class().from_spec({})


def accepts_modality(catalog: ModelCatalogContract, model: str | None, modality: str, direction: str = "input") -> bool:
    """Whether *model* takes *modality* on *direction* (``input`` or ``output``).

    An unknown model, and a known one that lists no ``modalities``, are not filtered: True.
    """
    info = catalog.info(model)
    if info is None or info.modalities is None:
        return True
    return modality in (info.modalities.get(direction) or ())


def estimate_model_cost_usd(
    model: str,
    usage: Mapping[str, Any] | None,
    *,
    pricing_override: Mapping[str, Any] | None = None,
) -> float | None:
    """Estimate text-token cost from the catalog's rates and the provider's usage; ``None`` when a rate is unknown."""
    if not isinstance(usage, Mapping):
        return None
    prompt_raw = usage.get("prompt_tokens")
    completion_raw = usage.get("completion_tokens")
    if prompt_raw is None or completion_raw is None:
        return None
    try:
        prompt_tokens = max(0, int(prompt_raw))
        completion_tokens = max(0, int(completion_raw))
    except (TypeError, ValueError):
        return None

    info = current_catalog().info(model) if model else None
    pricing = dict(info.pricing) if info is not None else {}
    if isinstance(pricing_override, Mapping):
        pricing.update(pricing_override)
    input_rate = pricing.get("input_per_million_tokens")
    output_rate = pricing.get("output_per_million_tokens")
    if input_rate is None or output_rate is None:
        return None

    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, Mapping) else {}
    cached_raw = (
        details.get("cached_tokens")
        or details.get("cache_read_input_tokens")
        or usage.get("cache_read_input_tokens")
        or usage.get("cached_tokens")
        or 0
    )
    try:
        cached_tokens = min(prompt_tokens, max(0, int(cached_raw)))
        input_rate = float(input_rate)
        output_rate = float(output_rate)
        cached_rate = float(pricing.get("cached_input_per_million_tokens", input_rate))
    except (TypeError, ValueError):
        return None
    if min(input_rate, output_rate, cached_rate) < 0:
        return None
    uncached_tokens = prompt_tokens - cached_tokens
    return (uncached_tokens * input_rate + cached_tokens * cached_rate + completion_tokens * output_rate) / 1_000_000
