#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which value a model setting takes: the matching ``spec.models[]`` row, then the deprecated ``spec.llm``."""

from __future__ import annotations

import logging
from typing import Any

from mas.runtime.engine.llm_request import model_entry_from_manifest
from mas.runtime.spec.model_ref import primary_model_binding

logger = logging.getLogger(__name__)

_LLM_SPEC_DEPRECATION = "spec.llm is deprecated; declare model settings under spec.models[] instead"


def primary_model_entry(spec: dict[str, Any], *, model: str | None = None) -> dict[str, Any] | None:
    if model:
        return model_entry_from_manifest({"spec": spec}, model=model)
    entry = primary_model_binding({"spec": spec} if spec else {})
    return entry or model_entry_from_manifest({"spec": spec}, model=model)


def warn_llm_spec_fallback(field: str) -> None:
    logger.warning("%s (read %s from spec.llm)", _LLM_SPEC_DEPRECATION, field)


def resolve_sampling_param(manifest: dict | None, key: str, default: float, *, model: str | None = None) -> float:
    """Read a sampling param from the matching ``spec.models[]`` row, then ``spec.llm``."""
    spec = (manifest or {}).get("spec") or {}
    entry = primary_model_entry(spec, model=model)
    if entry and key in entry:
        return float(entry[key])
    llm = spec.get("llm") or {}
    if key in llm:
        warn_llm_spec_fallback(key)
        return float(llm[key])
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    name = model or (entry or {}).get("model")
    info = default_model_catalog().get(str(name) if name else None)
    if info is not None and key in info.defaults:
        return float(info.defaults[key])
    return default
