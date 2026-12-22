#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Layers that stand in for a real one in stack tests."""

from __future__ import annotations

from typing import Any

from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.delegation_api import LINK_USES
from mas.library.standard.lib.stack import Envelope, Layer, StackError


class MockLower(Layer):
    """A bottom layer that records what it received and answers ``"ok"``."""

    needs_lower = False
    USES = LINK_USES  # it carries every intent, the caller's headers included

    def __init__(self, answer: Any = "ok", **flags: bool) -> None:
        super().__init__()
        self.seen: list[Envelope] = []
        self.answer = answer
        self._flags = capability_set(**flags)

    def capabilities(self) -> dict[str, bool]:
        return dict(self._flags)

    async def asend(self, envelope: Envelope) -> Any:
        self.seen.append(envelope)
        return self.answer


class MockFailingLayer(Layer):
    """A layer above the bottom that fails every send whose ``target`` is in ``targets``.

    Test support for the error path: what a stack does when a layer raises.
    """

    def __init__(self, *, targets: tuple[str, ...] = (), message: str = "layer failed") -> None:
        super().__init__()
        self.targets = frozenset(targets)
        self.message = message

    async def asend(self, envelope: Envelope) -> Any:
        if str(envelope.meta.get("target") or "") in self.targets:
            raise StackError(self.message)
        return await super().asend(envelope)
