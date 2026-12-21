#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one place that duck-types: the link at the bottom of an ``agent_comm`` stack.

A released ``agent_comm`` link (``send(target, task, ...)``) never subclassed ``Layer``, so what it offers beyond
``send`` is found by name. ``adapt_bottom`` turns one into a ``Layer`` and every other module of the stack reads
layers by their declared contract.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mas.library.standard.lib.comm.capabilities import read_capabilities
from mas.library.standard.lib.comm.delegation_api import link_uses
from mas.library.standard.lib.comm.payload import intents_honoured_by
from mas.library.standard.lib.comm.send_async import asend_via
from mas.library.standard.lib.stack.agent_comm import call_kwargs
from mas.library.standard.lib.stack.carrier import NO_CARRIER, Carrier
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.errors import StackError
from mas.library.standard.lib.stack.layer import Handler, Layer, LinkIdentity


def _probe(target: Any, name: str, default: Any = None) -> Any:
    """``target.<name>``, or ``default``: the single lookup by name a link released before layers needs."""
    return getattr(target, name, default)


def _method(target: Any, name: str) -> Callable[..., Any] | None:
    fn = _probe(target, name)
    return fn if callable(fn) else None


def _call_if_present(target: Any, name: str) -> None:
    fn = _method(target, name)
    if fn is not None:
        fn()


def adapt_bottom(item: Any) -> Layer:
    """``item`` as the bottom layer of a stack: a ``Layer`` as it is, a link with ``asend`` or ``send`` through
    :class:`LinkLayer`. Anything else is refused with the reason."""
    if isinstance(item, Layer):
        return item
    if _method(item, "asend") is None and _method(item, "send") is None:
        raise ValueError("the bottom layer must be a link with asend (or the sync send)")
    return LinkLayer(item)


class LinkLayer(Layer):
    """A link with ``send(target, task, ...)`` as the bottom layer of a stack. ``link`` is the link itself."""

    needs_lower = False

    def __init__(self, link: Any) -> None:
        super().__init__()
        self.link = link

    @property
    def plugin_id(self) -> str:  # type: ignore[override]
        return str(_probe(self.link, "plugin_id", "") or "")

    @property
    def endpoint(self) -> str:  # type: ignore[override]
        return str(_probe(self.link, "endpoint", "") or "")

    @property
    def fabric_id(self) -> int | None:  # type: ignore[override]
        value = _probe(self.link, "fabric_id")
        return value if isinstance(value, int) else None

    @property
    def agent_id(self) -> str:  # type: ignore[override]
        return str(_probe(self.link, "agent_id", "") or "")

    @property
    def carrier(self) -> Carrier:  # type: ignore[override]
        declared = _probe(self.link, "CARRIER")
        return declared if isinstance(declared, Carrier) else NO_CARRIER

    @property
    def session(self) -> str:
        """The MAS session the wrapped link was built for, if it has one."""
        return str(_probe(self.link, "session", None) or _probe(self.link, "session_id", "") or "")

    def bind(self, lower: Layer) -> None:
        super().bind(lower)
        fn = _method(self.link, "bind")
        if fn is not None:
            fn(lower)

    def bind_above(self, above: Sequence[Layer]) -> None:
        super().bind_above(above)
        fn = _method(self.link, "bind_above")
        if fn is not None:
            fn(above)

    def capabilities(self) -> dict[str, bool] | None:  # type: ignore[override]
        return read_capabilities(self.link)

    def honoured_send_intents(self) -> frozenset[str] | None:
        return intents_honoured_by(self.link)

    def uses(self) -> frozenset[str]:
        return link_uses(self.link)

    def start(self) -> None:
        if not self._started:
            _call_if_present(self.link, "start")
            self._started = True

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            _call_if_present(self.link, "stop")

    def serve(self, handler: Handler) -> Handler:
        """The link takes the inbound chain when it has ``serve``; otherwise the layers above cannot decode."""
        fn = _method(self.link, "serve")
        if fn is None:
            raise StackError(f"{type(self.link).__name__} cannot pass inbound requests to the layers above it")
        result = fn(handler)
        return handler if result is None else result

    async def peer_facts(self, envelope: Envelope) -> Mapping[str, Any]:
        if isinstance(self.link, LinkIdentity):
            return await self.link.apeer_facts(str(envelope.meta.get("target") or ""))
        return {}

    async def asend(self, envelope: Envelope) -> Any:
        target = str(envelope.meta["target"])
        return await asend_via(self.link, target, envelope.payload, **call_kwargs(envelope))
