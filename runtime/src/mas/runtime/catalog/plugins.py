#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Load catalog plugins by name from the registry. No imports between plugins."""

from __future__ import annotations

from typing import Any

from mas.runtime.catalog.contract import ArtifactFormat, ArtifactVerifier, BundleCodec, CatalogSource
from mas.runtime.catalog.errors import Unsupported
from mas.runtime.catalog.types import LibraryConfig


def _load(category: str, name: str) -> type:
    from mas.runtime.registry import get_registry

    info = get_registry().get(category, name)
    if info is None:
        raise Unsupported(f"no {category} plugin named {name!r}; install the library that ships it")
    return info.load_class()


def catalog_source(config: LibraryConfig, **kwargs: Any) -> CatalogSource:
    cls = _load("catalog_source", config.protocol)
    return cls(config, **kwargs)


def artifact_format(name: str) -> ArtifactFormat:
    cls = _load("artifact_format", name)
    return cls()


def bundle_codec(name: str) -> BundleCodec:
    cls = _load("bundle_codec", name)
    return cls()


def artifact_verifier(name: str) -> ArtifactVerifier:
    cls = _load("artifact_verifier", name)
    return cls()


def default_format_for(kind: str, explicit: str = "") -> str:
    if explicit:
        return explicit
    if kind == "skill":
        return "agent-skill"
    if kind == "prompt":
        return "prompt"
    return ""


def default_codec_for(explicit: str = "", *, archive: str = "") -> str:
    if explicit:
        return explicit
    if archive in {"tar.gz", "tar-gz", "tgz", "application/gzip"}:
        return "tar-gz"
    if archive in {"zip", "application/zip"}:
        return "zip"
    return "tree"
