#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One reader and validator for the manifests the registry ships and a workspace may override: aliases and defaults.

Each is a package resource (``aliases.yaml``, ``defaults.yaml``) with a schema beside it. A bare mapping (the
``aliases:`` or ``defaults:`` block of ``config.yaml``) is wrapped into a full manifest before it is checked, so both
forms go through the same schema. Keys come out trimmed and lower case, blank entries dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

_FULL = {"apiVersion", "kind", "metadata", "spec"}


@dataclass(frozen=True)
class ManifestKind:
    """``kind`` of the manifest, its ``schema`` resource, what it is called in a message, and the ``spec`` key that
    holds the mapping (``None``: the whole ``spec`` is the mapping)."""

    kind: str
    schema: str
    label: str
    spec_key: str | None = None


def load_resource_yaml(name: str) -> dict[str, Any]:
    raw = yaml.safe_load(resources.files("mas.runtime").joinpath(name).read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, dict) else {}


@lru_cache(maxsize=None)
def _schema(resource: str) -> dict[str, Any]:
    return load_resource_yaml(resource)


def clean_mapping(raw: Any) -> dict[str, str]:
    """``raw`` as ``{trimmed lower-case key: text}``, blank keys and values left out; not a mapping: empty."""
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip().lower(): str(v) for k, v in raw.items() if str(k).strip() and str(v).strip()}


def mapping_of(manifest: Any, kind: ManifestKind) -> dict[str, str]:
    """The mapping a full manifest holds (a legacy top-level ``aliases`` key is read too)."""
    if not isinstance(manifest, dict):
        return {}
    if kind.spec_key and isinstance(manifest.get(kind.spec_key), dict):
        return clean_mapping(manifest[kind.spec_key])
    spec = manifest.get("spec") or {}
    if not isinstance(spec, dict):
        return {}
    return clean_mapping(spec.get(kind.spec_key) if kind.spec_key else spec)


def validate_manifest(raw: Any, kind: ManifestKind, *, name: str) -> dict[str, str]:
    """Check ``raw`` (a manifest, or a bare mapping to wrap) against the schema of ``kind`` and flatten it."""
    if not isinstance(raw, dict):
        raise ValueError(f"{name}: {kind.label} manifest must be a mapping")
    if _FULL.issubset(raw):
        manifest = raw
    else:
        manifest = {
            "apiVersion": "mas/v1",
            "kind": kind.kind,
            "metadata": {"name": name},
            "spec": {kind.spec_key: raw} if kind.spec_key else raw,
        }
    try:
        Draft202012Validator(_schema(kind.schema)).validate(manifest)
    except ValidationError as exc:
        raise ValueError(f"{name}: invalid {kind.label} manifest: {exc.message}") from exc
    return mapping_of(manifest, kind)
