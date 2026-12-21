#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A stack for a host that serves a protocol itself: the host is the transport at the bottom.

An A2A HTTP server accepts requests on its own socket. The layers a listen row names (``release``, ``identity``) sit
above it as they do above a link, so the host needs a bottom that sends nothing and keeps the handler it is given.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

from mas.library.standard.lib.stack.core import Stack
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.errors import StackError
from mas.library.standard.lib.stack.layer import Layer


class Hosted(Layer):
    """The bottom of a stack the host serves: it receives nothing itself and sends nothing."""

    needs_lower: ClassVar[bool] = False

    async def asend(self, envelope: Envelope) -> Any:
        raise StackError("a hosted endpoint only serves: it has no link to send on")


def hosted_stack(layers: Sequence[Layer]) -> Stack:
    """``layers`` (bottom first) above a hosting bottom."""
    return Stack([Hosted(), *layers])
