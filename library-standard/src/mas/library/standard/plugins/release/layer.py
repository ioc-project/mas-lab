#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The release layer: a policy decides whether a reply, or a message this side sends, may leave.

Row (an agent chain; the plugin and its attributes are the policy's)::

    - type: release
      params:
        policy:
          plugin: deny-pattern
          params: {deny: ["salary"]}
        timeout: 30        # seconds for each decision
        authorize: payroll # optional: an Authorization row; who it allows may receive what the policy would block

For an ``in`` exchange (a caller asked) the layer calls the handler, then asks the policy about the reply. For an
``out`` exchange (this side sends on its own, such as a push) the payload that is about to leave is what it asks about,
before the handler sends it. A refusal raises :class:`ReleaseRefused` and nothing leaves. A stream has no single
payload to judge, so a streaming exchange is refused before it starts.

``authorize`` is the same ``Authorization`` row an identity layer names for who may call (a list, the keys the schemes
issued at run time, a team read at each decision); the host inlines it as it does there. Who it allows is *authorized*
on the candidate, and a policy decides what that means (``deny-pattern``: a match may go to them). The row is asked
for the recipient the identity layer verified; without a recipient, or when the row fails or is slow, nobody is
authorized.

Leave the row out of the chain and nothing is loaded and nothing is asked.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any, ClassVar

from mas.library.standard.lib import authorize as authorizers
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.errors import ReleaseRefused, StackError
from mas.library.standard.lib.stack.exchange import DIRECTION, OPERATION, OUT, TASK, reply_bytes
from mas.library.standard.lib.stack.layer import Handler, Layer
from mas.library.standard.plugins.release import policy as policies
from mas.library.standard.plugins.release.controller import DEFAULT_TIMEOUT, ReleaseController


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def _bytes(value: Any) -> bytes:
    try:
        return reply_bytes(value)
    except TypeError:
        raise ReleaseRefused("unjudgeable") from None


class ReleaseLayer(Layer):
    """Judge what leaves. See the module text."""

    needs_lower: ClassVar[bool] = True
    priority: ClassVar[int | None] = 15
    REFUSES_STREAMING: ClassVar[bool] = True
    protocol_layer: ClassVar[bool] = True
    self_contained: ClassVar[bool] = True

    def __init__(
        self,
        *,
        policy: Mapping[str, Any],
        timeout: float = DEFAULT_TIMEOUT,
        authorize: Mapping[str, Any] | None = None,
        services: Mapping[str, Any] | None = None,
        agent_id: str = "",
        plugins: Mapping[str, type[policies.ReleasePolicy]] | None = None,
        **unknown: Any,
    ) -> None:
        super().__init__()
        if unknown:
            raise StackError(f"release: unknown parameter {sorted(unknown)[0]!r}")
        try:
            built = policies.build(policy, plugins=plugins)
            self._controller = ReleaseController(built, timeout=timeout)
        except (policies.ReleaseError, ValueError) as exc:
            raise StackError(f"release: {exc}") from None
        self.agent_id = str(agent_id or "")
        self._timeout = float(timeout)
        self._authorizer: authorizers.Authorizer | None = None
        if authorize is not None:
            if not isinstance(authorize, Mapping):
                raise StackError("release: authorize names a policy the host has not inlined (an Authorization row)")
            try:
                self._authorizer = authorizers.build(authorize, services=services)
            except authorizers.AuthorizeError as exc:
                raise StackError(f"release: authorize: {exc}") from None

    async def _authorized(self, recipient: str, claims: Any) -> bool:
        """May ``recipient`` receive what a policy would block? No policy, no recipient, a failure, a timeout: no."""
        if self._authorizer is None or not recipient:
            return False
        try:
            decision = await asyncio.wait_for(
                self._authorizer.decide(recipient, dict(claims) if isinstance(claims, Mapping) else {}), self._timeout
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # what the provider says may hold a value: only that it failed is kept
            return False
        return decision.allow is True

    async def _candidate(self, envelope: Envelope, payload: bytes) -> policies.Candidate:
        meta = envelope.meta
        metadata = meta.get("metadata")
        recipient = str(meta.get("owner") or meta.get("sender") or "")
        return policies.Candidate(
            authorized=await self._authorized(recipient, meta.get("claims")),
            agent_id=self.agent_id,
            recipient=recipient,
            destination=str(meta.get("destination") or ""),
            operation=str(meta.get(OPERATION) or TASK),
            direction=str(meta.get(DIRECTION) or "in"),
            task_id=str(meta.get("task_id") or ""),
            context_id=str(meta.get("context_id") or ""),
            payload=payload,
            metadata=_json(metadata) if metadata else b"",
        )

    def serve(self, handler: Handler) -> Handler:
        async def released(envelope: Envelope) -> Any:
            if envelope.meta.get("stream"):
                raise ReleaseRefused("streaming")
            if envelope.meta.get(DIRECTION) == OUT:
                await self._controller.release(await self._candidate(envelope, _bytes(envelope.payload)))
                return await handler(envelope)
            reply = await handler(envelope)
            await self._controller.release(await self._candidate(envelope, _bytes(reply)))
            return reply

        return released

    def stop(self) -> None:
        if self._stopped:
            return
        super().stop()
        self._controller.close()
