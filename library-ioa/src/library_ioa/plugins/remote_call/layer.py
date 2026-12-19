#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""layer/remote-call: call a method of a remote contract and wait for its answer, over the transport below.

The layer sends a request once and never again. It reads until the answer to this request arrives, ignores any other
document (a bounded number of them), and stops at the deadline. It does not know the contract or the transport.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from typing import Any

from mas.library.standard.lib.stack import LayerLifecycle
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

from library_ioa.plugins.remote_call import wire

# Documents that are not the answer (a foreign id, a replay, garbage) are ignored up to this many, then it is a failure.
MAX_IGNORED = 32


class RemoteError(RuntimeError):
    """The remote end answered, and the answer is a refusal. ``code`` is the remote's own."""

    def __init__(self, code: str) -> None:
        super().__init__(f"the remote refused ({code[:64]})")
        self.code = code


class RemoteCallLayer(LayerLifecycle):
    """The remote call protocol over a transport (``exchange``) below it."""

    protocol_layer = True
    per = "destination"
    call_kinds = ("remote_call",)
    priority = 0

    def __init__(self, inner: Any, *, max_bytes: int = wire.MAX_BYTES) -> None:
        super().__init__()
        self.inner = inner
        self.max_bytes = int(max_bytes)

    @classmethod
    def wrap(
        cls, inner: Any, params: dict[str, Any] | None = None, *, call_kinds: tuple[str, ...] | None = None
    ) -> RemoteCallLayer:
        del call_kinds
        if not hasattr(inner, "exchange"):
            raise AgentCommError("the remote-call layer needs a remote call transport below it")
        raw: Mapping[str, Any] = params or {}
        return cls(inner, max_bytes=int(raw.get("max_bytes") or wire.MAX_BYTES))

    async def acall(
        self, contract: str, method: str, params: dict[str, Any], *, timeout: float, wait: bool = True
    ) -> Any:
        """Send one request; with ``wait``, the ``result`` of its answer (``RemoteError`` for a refusal).

        ``TimeoutError`` when no answer arrives within ``timeout`` seconds. Without ``wait`` the request is sent and
        nothing is read (the transport still reports a failure to send).
        """
        doc = wire.request(contract, method, params, deadline=time.time() + timeout)
        stream = self.inner.exchange(wire.encode(doc, max_bytes=self.max_bytes), timeout)
        try:
            ignored = 0
            async for data in stream:
                if not wait:
                    return None
                try:
                    reply = wire.parse_answer(data, expect_id=doc["id"], max_bytes=self.max_bytes)
                except wire.WireError:
                    ignored += 1
                    if ignored > MAX_IGNORED:
                        raise AgentCommError("the remote sent too many documents that are not the answer") from None
                    continue
                if not reply["ok"]:
                    raise RemoteError(reply["error"]["code"])
                return reply.get("result")
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()
        if not wait:
            return None
        raise TimeoutError("no answer before the deadline")
