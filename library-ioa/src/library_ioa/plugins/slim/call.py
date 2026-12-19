#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""layer/slim under a tool protocol: one peer on a node that opens a duplex stream to a named server."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Mapping
from typing import Any

from mas.library.standard.lib.stack import LayerLifecycle
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

from library_ioa.plugins.slim.service import SlimService
from library_ioa.plugins.slim.substrate import SlimPeer, SlimStream

SCHEME = "slim://"


def peer_of(url: str) -> str:
    """The three-part ``org/ns/name`` a ``slim://org/ns/name`` url names, or ``AgentCommError``."""
    value = str(url or "").strip()
    if not value.startswith(SCHEME):
        raise AgentCommError(f"not a SLIM url: {url!r} (expected slim://<org>/<ns>/<name>)")
    parts = value[len(SCHEME) :].split("/")
    if len(parts) != 3 or not all(parts):
        raise AgentCommError(f"a SLIM url names a server as slim://<org>/<ns>/<name>, got {url!r}")
    return "/".join(parts)


def local_name(identity: str, row_id: str) -> str:
    """The app name of a client: the row's ``identity`` and its id, with every character SLIM refuses made '-'."""
    return f"{identity}/{re.sub(r'[^A-Za-z0-9_-]', '-', str(row_id)) or 'client'}"


class SlimCallTransport(LayerLifecycle):
    """The SLIM transport of a tool server: ``open_stream`` gives a protocol layer a stream to the server.

    The node connection starts on the first stream and stops with the layer. ``slim`` holds the params of the
    ``slim`` layer (``url`` of the node, ``identity``, ``secret``, ...), the same row an agent link uses.
    """

    protocol_layer = False

    def __init__(self, service: SlimService, *, peer: str, name: str) -> None:
        super().__init__()
        self.peer = peer
        self._peer = SlimPeer(service, name=name)
        self._service = service
        self._lock = threading.Lock()

    @classmethod
    def from_params(cls, params: Mapping[str, Any] | None, *, peer: str, row_id: str) -> SlimCallTransport:
        service = SlimService.from_params(dict(params or {}))
        return cls(service, peer=peer_of(peer), name=local_name(service.identity, row_id))

    def __repr__(self) -> str:
        return f"SlimCallTransport(peer={self.peer!r})"

    def _ensure_started(self) -> None:
        with self._lock:
            if self._stopped:
                raise AgentCommError("slim link is stopped")
            if self._peer.app is None:
                self._peer.start()

    async def open_stream(self) -> SlimStream:
        """A new stream to the server. Starts the peer first; every call opens its own stream."""
        await asyncio.to_thread(self._ensure_started)
        return await self._peer.aopen(self.peer, label=self.peer)

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self._peer.stop()
        self._service.close()
