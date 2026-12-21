#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a layer can reach at the bottom of a call chain: a tool or peer prober, and a provider with its own probe."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.runtime.layers.probe import PeerProber, ToolProber, peer_prober_for, provider_prober_for, tool_prober_for
from mas.runtime.reliability.provider_caps import Probe


class _Body(ToolProber, PeerProber):
    owns_call_identity = True


class _Layer:
    def __init__(self, inner: Any) -> None:
        self.inner = inner


class _Provider:
    async def probe(self) -> Probe:
        return Probe(ok=True)


class _Leaf:
    def __init__(self, provider: Any) -> None:
        self.provider = provider


def test_the_probers_at_the_bottom_of_a_chain_are_found_through_the_layers() -> None:
    body = _Body()
    chain = _Layer(_Layer(body))
    assert tool_prober_for(chain) is body and peer_prober_for(chain) is body
    assert tool_prober_for(_Layer(object())) is None and peer_prober_for(_Layer(object())) is None


def test_a_body_that_cannot_probe_says_so() -> None:
    with pytest.raises(NotImplementedError):
        asyncio.run(ToolProber().aprobe_tool("t", {}))
    with pytest.raises(NotImplementedError):
        asyncio.run(PeerProber().aprobe_peer("p"))


def test_the_provider_that_can_probe_itself_is_found_down_the_chain() -> None:
    provider = _Provider()
    assert provider_prober_for(_Layer(_Layer(provider))) is provider
    assert provider_prober_for(_Layer(_Leaf(provider))) is provider  # a route leaf holding its provider
    assert provider_prober_for(_Layer(_Leaf(object()))) is None
    assert provider_prober_for(None) is None
