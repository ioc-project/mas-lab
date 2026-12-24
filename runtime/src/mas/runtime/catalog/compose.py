#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compose the http transport under a catalog_source. Same stack MCP tools use."""

from __future__ import annotations

from typing import Any

from mas.runtime.catalog.types import LibraryConfig


def catalog_http_params(config: LibraryConfig, url: str) -> dict[str, Any]:
    """Params of the ``http`` layer under a catalog protocol. Pin is on; MCP tool servers leave it off."""
    params: dict[str, Any] = {
        "url": url,
        "pin": True,
        "local": config.trust.local,
        "follow_redirects": False,
        "timeout": 30.0,
    }
    if config.headers:
        params["headers"] = dict(config.headers)
    return params


def compose_catalog_http(config: LibraryConfig, url: str) -> Any:
    """Pinned ``http`` plus identity (and later other protocol-role layers) from the library row."""
    from mas.runtime.layers.compose import apply_layer, apply_protocol_pipeline

    inner = apply_layer(None, {"layer": "http", "for": ["catalog"], "params": catalog_http_params(config, url)})
    spec = dict(config.connection)
    return apply_protocol_pipeline(inner, spec, kind="catalog", skip=frozenset({"http"}))
