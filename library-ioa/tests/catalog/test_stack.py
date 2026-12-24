#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Catalog sources compose pinned http at the runtime boundary, like MCP."""

from __future__ import annotations

import importlib

import pytest
from library_ioa.plugins.github.source import GitHubCatalogSource
from library_ioa.plugins.http_index.source import HttpIndexCatalogSource
from library_ioa.plugins.http_layer import HttpCallTransport
from mas.runtime.contracts.agent_comm import AgentCommError


def test_github_protocol_layers_is_pinned_http() -> None:
    steps = GitHubCatalogSource.protocol_layers(
        {"url": "https://github.com/acme/skills", "api_url": "https://api.github.com"}
    )
    assert [step["layer"] for step in steps] == ["http"]
    assert steps[0]["for"] == ["catalog"]
    assert steps[0]["params"]["pin"] is True
    assert steps[0]["params"]["url"] == "https://api.github.com"


def test_http_index_protocol_layers_is_pinned_http() -> None:
    steps = HttpIndexCatalogSource.protocol_layers({"url": "https://index.example/skills/"})
    assert [step["layer"] for step in steps] == ["http"]
    assert steps[0]["params"]["pin"] is True
    assert steps[0]["params"]["url"] == "https://index.example/skills/"


def test_pinned_http_refuses_a_private_host() -> None:
    with pytest.raises(AgentCommError, match="private"):
        HttpCallTransport(url="http://127.0.0.1:9/", pin=True)
    HttpCallTransport(url="http://127.0.0.1:9/", pin=True, local=True)
    HttpCallTransport(url="http://10.1.2.3/mcp")


def test_pull_store_lock_live_in_ctl() -> None:
    import mas.ctl.library.lock  # noqa: F401
    import mas.ctl.library.pull  # noqa: F401
    import mas.ctl.library.store  # noqa: F401

    for name in ("mas.runtime.catalog.pull", "mas.runtime.catalog.store", "mas.runtime.catalog.lock"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)
