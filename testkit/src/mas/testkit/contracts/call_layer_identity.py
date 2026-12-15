#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The hermetic worlds the call layer kit drives an identity layer in.

An identity layer presents the agent's identity on every outbound request: on a send stack (above a transport, one
message at a time) and on a call stack (an ``httpx.Auth`` on the HTTP transport of a model or tool call). Nothing here
touches a network: the wallet is a scripted scheme, the send stack ends in a lower layer that records what reaches it,
and the call stack's transport is an ``httpx.MockTransport`` that records the requests and can answer a 401 once.

A layer declares that it binds an identity by the class attribute ``binds_identity = True``; the kit then builds it
over a wallet of its own (``cls(identity=, scheme=, caller=, audience=)``) and drives it here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx
from mas.library.standard.lib.identity.caller import Caller
from mas.library.standard.lib.identity.contract import (
    CAP_REVOKE,
    Evidence,
    IdentityError,
    IdentityInfo,
    IdentityScheme,
    PresentRequest,
)
from mas.library.standard.lib.stack import AuthorizableTransport, Envelope, Layer

MAIN = "main"
PEER = "https://peer.example"
TOKEN = "Bearer kit-wallet-token"
NOW = 1_700_000_000.0


class KitWallet(IdentityScheme):
    """A wallet of one identity. ``off`` presents nothing (the none scheme); otherwise one bearer header.

    It counts what it is asked: ``asked`` holds the phase of every ``present``. The evidence is never reusable, so
    the caller does not answer from a cache and every request asks the wallet."""

    scheme: ClassVar[str] = "kit"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_REVOKE})
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object", "additionalProperties": False}

    def __init__(self, *, off: bool = False) -> None:
        self.off = off
        self.revoked: set[str] = set()
        self.asked: list[str] = []

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> KitWallet:
        return cls()

    def identities(self) -> Sequence[IdentityInfo]:
        status = "revoked" if MAIN in self.revoked else "active"
        return [IdentityInfo(id=MAIN, kind="agent", subject="", labels=[], status=status)]

    def select(self, req: PresentRequest) -> str | None:
        return None if MAIN in self.revoked else MAIN

    async def present(self, req: PresentRequest) -> Evidence:
        self.asked.append(str(req.get("phase", "initiate")))
        if MAIN in self.revoked:
            raise IdentityError("revoked")
        if self.off:
            return Evidence(valid_until=req["now"] + 60)
        return Evidence(headers={"authorization": TOKEN}, valid_until=req["now"] + 60)

    async def revoke(self, ref: str) -> None:
        if ref != MAIN:
            raise IdentityError("no_credential")
        self.revoked.add(ref)


class Recorder(Layer):
    """The lower layer of a send stack: records every message that reaches it."""

    needs_lower = False
    endpoint = PEER

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Envelope] = []

    async def asend(self, envelope: Envelope) -> Any:
        self.sent.append(envelope)
        return "ok"


class Relay(Layer):
    """A layer between the identity layer and the recorder that passes every message on as it is."""

    async def asend(self, envelope: Envelope) -> Any:
        return await self._require().asend(envelope)


@dataclass
class SendWorld:
    """An identity layer over ``between`` pass-through layers and a recorder."""

    layer: Any
    lower: Recorder
    caller: Caller
    wallet: KitWallet

    def send(self, n: int) -> Any:
        envelope = Envelope(payload=f"message {n}", meta={"message_id": f"m{n}", "context_id": "c1"})
        return asyncio.run(self.layer.asend(envelope))

    def message(self, n: int) -> Envelope:
        return Envelope(payload=f"message {n}", meta={"message_id": f"m{n}", "context_id": "c1"})

    @property
    def left(self) -> int:
        return len(self.lower.sent)


def send_world(cls: type, *, off: bool = False, between: int = 0) -> SendWorld:
    wallet = KitWallet(off=off)
    caller = Caller("kit", wallet, clock=lambda: NOW)
    layer = cls(identity="kit", scheme="kit", caller=caller, audience={"protocol": "a2a", "target": PEER})
    chain: list[Layer] = [layer, *(Relay() for _ in range(between))]
    lower = Recorder()
    for above, below in zip(chain, [*chain[1:], lower], strict=True):
        above.bind(below)
    return SendWorld(layer, lower, caller, wallet)


class MockHttpTransport(AuthorizableTransport):
    """A call transport over ``httpx.MockTransport``: the requests it serves are kept, and it can answer a 401."""

    url = PEER + "/rpc"

    def __init__(self, *, challenge_first: bool = False) -> None:
        self._auth: httpx.Auth | None = None
        self._guard: Callable[[httpx.Request], None] | None = None
        self.challenge_first = challenge_first
        self.served: list[httpx.Request] = []
        self.hooks: list[Any] = []

    def use_auth(self, auth: httpx.Auth, *, guard: Callable[[httpx.Request], None] | None = None) -> None:
        self._auth, self._guard = auth, guard

    def add_session_hook(self, hook: Any) -> None:
        self.hooks.append(hook)

    def _serve(self, request: httpx.Request) -> httpx.Response:
        self.served.append(request)
        if self.challenge_first and len(self.served) % 2 == 1 and request.headers.get("authorization") is not None:
            return httpx.Response(401, headers={"www-authenticate": 'Bearer realm="kit"'})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})

    def call(self, n: int) -> httpx.Response:
        async def run() -> httpx.Response:
            async with httpx.AsyncClient(transport=httpx.MockTransport(self._serve), auth=self._auth) as client:
                body = {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "t"}}
                return await client.post(self.url, json=body)

        return asyncio.run(run())


@dataclass
class CallWorld:
    """An identity layer installed on a mock HTTP transport."""

    layer: Any
    transport: MockHttpTransport
    caller: Caller
    wallet: KitWallet
    extra: list[Any] = field(default_factory=list)

    @property
    def left(self) -> int:
        return len(self.transport.served)


def call_world(cls: type, *, off: bool = False, challenge_first: bool = False) -> CallWorld:
    wallet = KitWallet(off=off)
    caller = Caller("kit", wallet, clock=lambda: NOW)
    transport = MockHttpTransport(challenge_first=challenge_first)
    cls.wrap(
        transport,
        {"identity": "kit", "scheme": "kit", "caller": caller, "audience": {"protocol": "llm", "target": PEER}},
        call_kinds=("llm",),
    )
    return CallWorld(None, transport, caller, wallet)
