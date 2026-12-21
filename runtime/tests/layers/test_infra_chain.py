#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bidirectional infra pipeline: a query goes forward until a handler answers; the reply comes back."""

from __future__ import annotations

from mas.runtime.layers.infra_chain import BidirectionalInfraPipeline, InfraChainContext


def test_bidirectional_pipeline_forward_short_circuit():
    calls: list[str] = []

    def cache(ctx: InfraChainContext):
        calls.append(f"fwd:{ctx.entry_id}")
        return {"content": "cached"}

    def llm(ctx: InfraChainContext):
        calls.append(f"fwd:{ctx.entry_id}")
        return None

    pipe = BidirectionalInfraPipeline(
        forward_handlers=[("cache", cache), ("llm", llm)],
    )
    ctx = InfraChainContext(query={"messages": []})
    reply, handled = pipe.forward_query(ctx)
    assert handled is True
    assert reply == {"content": "cached"}
    assert calls == ["fwd:cache"]


def test_bidirectional_pipeline_backward_transform():
    def cache_reply(ctx: InfraChainContext):
        return {**ctx.query, "cached": True}

    pipe = BidirectionalInfraPipeline(
        forward_handlers=[("cache", lambda _c: None)],
        reply_handlers=[("cache", cache_reply)],
    )
    ctx = InfraChainContext(query={"messages": []}, correlation_id=3)
    out = pipe.backward_reply(ctx, {"content": "hello"})
    assert out == {"content": "hello", "cached": True}
