#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A registry that is already built takes what a discovery refresh learns: its route table is rebuilt and swapped."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.lib.llm import discovery
from mas.library.standard.lib.llm.providers import llm_providers_from_manifest


class _Endpoint:
    kind = "fake"

    def __init__(self, name: str) -> None:
        self.name = name

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        return {"role": "assistant", "content": self.name}


@pytest.fixture(autouse=True)
def _clean_discovery() -> Any:
    discovery.clear_discovered_models()
    yield
    discovery.clear_discovered_models()


def test_the_registry_of_a_manifest_follows_the_discovery_of_its_endpoints() -> None:
    leaves = {
        "east": {"api_base": "http://east.invalid/v1", "allowed": "*", "api_key": {"secret": "k"}},
        "any": {"api_base": "http://any.invalid/v1", "api_key": {"secret": "k"}},
    }
    discovery._record("http://east.invalid/v1", ["alpha"])
    registry = llm_providers_from_manifest({"spec": {}}, llm_proxies=leaves)
    east, local = registry.providers()
    assert registry.provider_for("alpha") is east and registry.provider_for("beta") is local

    discovery._record("http://east.invalid/v1", ["alpha", "beta"])  # the endpoint was asked again
    assert registry.provider_for("beta") is east
