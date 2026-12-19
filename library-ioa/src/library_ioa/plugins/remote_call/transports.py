#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bottom of a remote call stack, chosen by the scheme of the url.

A transport sends one request document and yields each document it then receives (``exchange``). It knows nothing
of the contract. ``http(s)://`` is one POST, the answer is the body. ``local://<name>`` is a handler registered in this
process: no infra, for tests and for a remote that lives in the same process.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

from mas.library.standard.lib.stack import Envelope, LayerLifecycle
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

from library_ioa.plugins.remote_call import wire

#: A local remote: the request document in, one answer document (or a list of documents) out.
Handler = Callable[[bytes], Awaitable["bytes | str | list[bytes | str]"]]

_LOCAL: dict[str, Handler] = {}

FORMS = "http(s)://host/path or local://name"


def register_local(name: str, handler: Handler) -> None:
    """Serve ``local://<name>`` with ``handler`` in this process; a name already taken is refused."""
    if name in _LOCAL:
        raise AgentCommError(f"local remote {name!r} is already registered")
    _LOCAL[name] = handler


def unregister_local(name: str) -> None:
    _LOCAL.pop(name, None)


async def _echo(data: bytes) -> bytes:
    """``local://echo``: every request is answered ok, with no result. A target to try a hook or a stack against."""
    return wire.encode(wire.answer(wire.parse_request(data)["id"]))


register_local("echo", _echo)


class LocalTransport(LayerLifecycle):
    needs_lower = False

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name

    async def exchange(self, data: bytes, timeout: float) -> AsyncIterator[bytes | str]:
        handler = _LOCAL.get(self.name)
        if handler is None:
            raise AgentCommError(f"no local remote named {self.name!r}")
        out = await asyncio.wait_for(handler(data), timeout)
        for doc in out if isinstance(out, list) else [out]:
            yield doc


class HttpTransport(LayerLifecycle):
    """One POST per request on the http layer: https anywhere, plain http on loopback only."""

    needs_lower = False

    def __init__(self, url: str, headers: Mapping[str, str] | None, timeout: float, max_bytes: int) -> None:
        super().__init__()
        from mas.runtime.registry import get_registry

        info = get_registry().resolve_by_type("layer", "http")  # the http layer plugin, by name: no import of it
        if info is None:
            raise AgentCommError("the http layer plugin is not installed")
        self._layer = info.load_class()(url=url, headers=headers, timeout=timeout, max_message_size=max_bytes)

    async def exchange(self, data: bytes, timeout: float) -> AsyncIterator[bytes | str]:
        yield await asyncio.wait_for(self._layer.asend(Envelope(payload=data)), timeout)

    def stop(self) -> None:
        super().stop()
        self._layer.stop()


def transport_for(
    url: str, *, headers: Mapping[str, str] | None = None, timeout: float = 30.0, max_bytes: int = wire.MAX_BYTES
) -> Any:
    """The transport the scheme of ``url`` names; ``AgentCommError`` for any other."""
    scheme, _, rest = str(url or "").strip().partition("://")
    if scheme.lower() in {"http", "https"}:
        return HttpTransport(str(url).strip(), headers, timeout, max_bytes)
    if scheme == "local" and rest:
        return LocalTransport(rest)
    raise AgentCommError(f"a remote call url is {FORMS}")
