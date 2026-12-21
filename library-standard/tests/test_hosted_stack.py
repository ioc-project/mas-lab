#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A stack a host serves itself: the host is the bottom, the layers above it see every exchange."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.lib.stack import Envelope, Layer, StackError
from mas.library.standard.lib.stack.hosted import Hosted, hosted_stack


class Mark(Layer):
    def serve(self, handler: Any) -> Any:
        async def marked(envelope: Envelope) -> Any:
            return f"marked:{await handler(envelope)}"

        return marked


async def test_the_layers_above_a_hosted_bottom_wrap_the_handler_of_the_host() -> None:
    stack = hosted_stack([Mark()])

    async def agent(envelope: Envelope) -> str:
        return "answer"

    stack.start()
    assert await stack.serve(agent)(Envelope(payload="q")) == "marked:answer"
    stack.stop()


async def test_a_hosted_bottom_sends_nothing() -> None:
    with pytest.raises(StackError, match="only serves"):
        await Hosted().asend(Envelope(payload="q"))


async def test_a_layer_runs_any_other_exchange_through_the_layers_above_it() -> None:
    below = Layer()
    below.bind_above([Mark()])

    async def read(envelope: Envelope) -> str:
        return "task"

    assert await below.above_chain(read)(Envelope(payload="")) == "marked:task"
