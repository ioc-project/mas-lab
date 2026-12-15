#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Facts about many models, merged from LiteLLM, models.dev and our own facts file: how each one caches a prompt,
and the size of its context window.

The file is written by ``scripts/sync_model_data.py``; this module only reads it. The curated
``llm-model-catalog.yaml`` still decides what is allowed for a model it lists. This data says what a provider
does and what a model is, so a model the catalog does not list is not guessed at.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from mas.runtime.engine.llm_model_catalog import _base_model_id

_DATA_PATH = Path(__file__).resolve().parents[1] / "spec" / "llm-model-data.json"


@dataclass(frozen=True)
class ModelFacts:
    """What the sources say about one model. A field they do not say is ``None`` (or empty for ``price``)."""

    caching: bool | None = None
    mode: str | None = None  # "explicit": the caller marks the prefix; "automatic": the provider does it
    min_tokens: int | None = None  # the shortest prefix the provider will cache
    price: dict[str, float] = field(default_factory=dict)  # per million tokens: read, write, write_1h
    context_window: int | None = None  # the most input tokens the model takes


@dataclass(frozen=True)
class ModelData:
    version: str
    models: dict[str, ModelFacts]
    _bare: dict[str, str] = field(default_factory=dict)

    def model_facts(self, model: str | None) -> ModelFacts | None:
        name = str(model or "").strip()
        if not name:
            return None
        if name in self.models:
            return self.models[name]
        for candidate in (name.split("/")[-1], _base_model_id(name)):
            key = self._bare.get(candidate)
            if key:
                return self.models[key]
        return None


def load_model_data(path: Path | None = None) -> ModelData:
    target = path or _DATA_PATH
    if not target.is_file():
        return ModelData(version="", models={})
    raw = json.loads(target.read_text(encoding="utf-8"))
    models: dict[str, ModelFacts] = {}
    for key, row in ((raw.get("spec") or {}).get("models") or {}).items():
        models[str(key)] = ModelFacts(
            caching=row.get("caching"),
            mode=row.get("mode"),
            min_tokens=row.get("min_tokens"),
            price=dict(row.get("price") or {}),
            context_window=row.get("context_window"),
        )
    bare: dict[str, str] = {}
    # a key with no provider prefix (the vendor's own id) wins over a host's copy of the same model
    for key in sorted(models, key=lambda k: ("/" in k, k)):
        bare.setdefault(_base_model_id(key), key)
    return ModelData(version=str((raw.get("metadata") or {}).get("version") or ""), models=models, _bare=bare)


@lru_cache(maxsize=1)
def default_model_data() -> ModelData:
    return load_model_data()


def model_facts(model: str | None) -> ModelFacts | None:
    """What the sources say about ``model``, or ``None`` when none knows it."""
    return default_model_data().model_facts(model)


def known_context_window(model: str | None) -> int | None:
    """The context window of ``model`` as the curated catalog or, failing that, the model data says; else ``None``.

    Never a guess: a caller that needs a number for an unknown model chooses (and says) its own fallback."""
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    info = default_model_catalog().get(model)
    if info is not None and info.context_window:
        return info.context_window
    facts = model_facts(model)
    return facts.context_window if facts is not None else None


DEFAULT_CACHE_BREAKPOINTS = {"system": True, "tools": True, "messages": 2}  # the markers a request gets by default


@dataclass(frozen=True)
class CacheMarkers:
    """Whether the default cache markers go on a request, and which source said so.

    ``markers`` is ``None`` when nothing knows the model: the protocol's own default then applies."""

    markers: bool | None
    by: str


def cache_marker_default(model: str | None) -> CacheMarkers:
    """The default prompt-cache markers for ``model``: the curated catalog first, then the model data.

    A catalog row that marks ``prompt_cache_breakpoints`` unsupported gets none; any other listed model gets them.
    For an unlisted model the data decides: markers where the caller marks the prefix (``explicit``), none where the
    provider caches by itself or not at all."""
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    info = default_model_catalog().get(model)
    if info is not None:
        supported = info.supports("prompt_cache_breakpoints")
        return CacheMarkers(supported, "model catalog")
    facts = model_facts(model)
    if facts is not None and (facts.caching is False or facts.mode):
        return CacheMarkers(facts.caching is not False and facts.mode == "explicit", "model data")
    return CacheMarkers(None, "protocol default")


def cache_record(model: str | None, setting: object = None) -> dict[str, object]:
    """What ``mas-ctl compile`` writes under a model row as ``model_data``.

    The facts of the model, the version of the data they came from, and the default cache markers decided on them
    (``prompt_cache_breakpoints``, left out when nothing knows the model, so the protocol default applies). A run
    takes the markers from this record, so the compiled spec is what ran: a newer data file does not change it.
    ``setting`` is the row's own ``prompt_cache_breakpoints``: it wins over the default and is not copied here."""
    data = default_model_data()
    facts = data.model_facts(model)
    out: dict[str, object] = {"data_version": data.version} if data.version else {}
    if facts is not None:
        for key, value in (("caching", facts.caching), ("mode", facts.mode), ("min_tokens", facts.min_tokens)):
            if value is not None:
                out[key] = value
    default = cache_marker_default(model)
    if default.markers is False and default.by == "model catalog":  # the catalog refuses markers even if asked
        out["prompt_cache_breakpoints"] = False
        out["decided_by"] = "model catalog: prompt_cache_breakpoints unsupported"
    elif setting is not None:
        out["decided_by"] = "spec.models[].prompt_cache_breakpoints"
    else:
        if default.markers is not None:
            out["prompt_cache_breakpoints"] = dict(DEFAULT_CACHE_BREAKPOINTS) if default.markers else False
        out["decided_by"] = default.by
    return out
