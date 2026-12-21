#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The layer contract: ``bind(lower)``, ``send``, ``asend``, ``serve``, ``start``, ``stop``, ``capabilities``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, ClassVar

from mas.library.standard.lib.comm.capabilities import capability_set, merge_capabilities
from mas.library.standard.lib.comm.delegation_api import class_link_uses
from mas.library.standard.lib.stack.carrier import NO_CARRIER, Carrier
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.errors import StackError
from mas.runtime.aio import await_on_loop, run_sync, warn_sync_plugin

Handler = Callable[[Envelope], Awaitable[Any]]
"""An inbound handler: one received request envelope in, the reply payload out."""


class LinkIdentity:
    """How a link or layer says who it is, so a caller can tell whether two of them ride the same fabric.

    Every attribute has a default, so a link that is nothing in particular needs to declare none of them:
    ``plugin_id`` is the plugin id, ``endpoint`` the address it reaches, ``fabric_id`` the id of the stack
    that built it (set by ``StackHandle``), ``agent_id`` the agent it speaks for.
    """

    plugin_id: str = ""
    endpoint: str = ""
    fabric_id: int | None = None
    agent_id: str = ""
    #: What this link's protocol carries (a ``Carrier``); None: nothing said, a layer asks below.
    CARRIER: ClassVar[Carrier | None] = None

    async def apeer_facts(self, target: str) -> Mapping[str, Any]:
        """What this link knows of the peer ``target`` before a send, as plain declarations (never a secret).

        None by default. A link that has read the peer's published description (an A2A agent card) returns
        what it declares, so a layer above can decide what to present.
        """
        return {}


class ChainMember(LinkIdentity):
    """What a class says about itself when it joins a chain a Flavour binds.

    Every hook has a default, read directly: a class that overrides none is a plain member.
    A link plugin that is not a ``Layer`` (a node transport, ``local-group``) subclasses this to take part in
    ``agent_name``, ``check_agent_id`` and ``shared_service``; a link that does not (the A2A SDK client)
    is a direct link, one agent at its own url.
    """

    #: Why an agent cannot be served from this process on this transport, or ``""``.
    LISTEN_REFUSAL: ClassVar[str] = ""

    #: True when an envelope header of this layer is a wire header (an HTTP header). False when only message
    #: metadata crosses the wire: a layer above then sends what it would send as headers in ``meta["metadata"]``
    #: under ``mas.headers``, and the receiving side reads them back as headers.
    WIRE_HEADERS: ClassVar[bool] = True

    #: True when this layer, sitting above a transport whose ``WIRE_HEADERS`` is False, sends its envelope headers as
    #: message metadata under ``mas.headers`` and reads them back from there. A transport honours inbound
    #: ``mas.headers`` only when a layer above it says so: with none, a peer cannot inject headers.
    HEADERS_IN_METADATA: ClassVar[bool] = False

    @classmethod
    def shared_service(cls, params: Mapping[str, Any]) -> Any:
        """One service for every agent of a stack (it has ``start()`` and ``close()``), or ``None``."""
        return None

    @classmethod
    def agent_name(cls, params: Mapping[str, Any], agent_id: str) -> str:
        """The address of ``agent_id`` on this layer; by default the agent id itself."""
        return agent_id

    @classmethod
    def check_agent_id(cls, params: Mapping[str, Any], agent_id: str) -> None:
        """Raise ``AgentCommError`` when this layer's grammar refuses ``agent_id``; by default it takes any."""
        return None


def admission_of(layers: Sequence[Layer]) -> Callable[[str], bool] | None:
    """The check of every layer in ``layers`` that has an opinion (a subject must pass all), or ``None`` if none has."""
    checks = [check for layer in layers if (check := layer.admission()) is not None]
    if not checks:
        return None
    return lambda subject: all(check(subject) for check in checks)


class Layer(ChainMember):
    """Base for every layer: a transport at the bottom, or a protocol above it.

    A layer above the bottom has ``needs_lower = True`` and forwards to the layer
    it was bound to. A transport sits at the bottom, sets ``needs_lower = False``
    and overrides ``send``. ``start`` and ``stop`` run at most once and never
    forward: the stack starts every layer itself, bottom first.

    A layer cannot turn a capability off: ``capabilities`` OR-merges the flags
    this layer declares with the ones below it.

    ``serve(handler)`` is the inbound side. It takes the handler of the layers
    above and returns the handler the layer below should call with what it
    received. The default returns ``handler`` unchanged: a layer that only acts
    on sends leaves inbound requests alone. A protocol layer
    returns a handler that decodes the request, calls ``handler``, and encodes
    the reply. A transport keeps the handler it is given and calls it for every
    request it receives. A layer that overrides ``serve`` ``wraps_inbound``.

    ``serve`` is one mechanism for both directions. The handler it wraps takes the request and returns the reply, so
    a layer acts on the request before it calls the handler and on the reply after, either part or neither (see
    :mod:`mas.library.standard.lib.stack.exchange`). A protocol layer passes every exchange it takes part in through
    the layers above it, not only the agent's turn: a read of its own state, and a message it originates (a push),
    reach them with ``meta["operation"]`` and ``meta["direction"]`` set.

    ``honoured_send_intents`` is ``None`` for a layer that does not limit the intents
    of a send; a layer that does returns the set it honours.
    """

    needs_lower: ClassVar[bool] = True
    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set()
    #: True for a layer that judges one answer, so a stream (which has none) must not be served below it.
    REFUSES_STREAMING: ClassVar[bool] = False

    def __init__(self, **_params: Any) -> None:
        self._lower: Layer | None = None
        self._above: tuple[Layer, ...] = ()
        self._started = False
        self._stopped = False

    def bind(self, lower: Layer) -> None:
        self._lower = lower

    def bind_above(self, above: Sequence[Layer]) -> None:
        """Tell this layer which layers sit above it in its stack (nearest first)."""
        self._above = tuple(above)

    @property
    def headers_in_metadata_above(self) -> bool:
        """True when a layer above that verifies inbound requests carries its headers as message metadata (see
        ``HEADERS_IN_METADATA``): only then are inbound ``mas.headers`` read, as a layer that does not verify would
        pass them on unchecked."""
        return any(layer.HEADERS_IN_METADATA and layer.wraps_inbound for layer in self._above)

    @property
    def verified_above(self) -> bool:
        """True when a layer above wraps what this one receives (it overrides ``serve``), so it may read more of the
        request than the text."""
        return any(layer.wraps_inbound for layer in self._above)

    def above_chain(self, terminal: Handler) -> Handler:
        """The layers above this one, around ``terminal``: what ``Stack.serve`` builds, for a step that is not the
        agent's turn. A protocol layer that answers a read of its own state runs it as ``terminal``, so the same
        layers see that exchange as they see a turn."""
        chain = terminal
        for layer in reversed(self._above):
            chain = layer.serve(chain)
        return chain

    @property
    def wire_headers_below(self) -> bool:
        """False when this layer, or one below it, carries only message metadata (see ``WIRE_HEADERS``).

        Walks down to the bottom, so a plain layer between a sender and the transport does not hide the transport.
        """
        layer: Layer | None = self
        while layer is not None:
            if not layer.WIRE_HEADERS:
                return False
            layer = layer._lower
        return True

    def _require(self) -> Layer:
        if self._lower is None:
            raise StackError(f"{type(self).__name__} is unbound")
        return self._lower

    def capabilities(self) -> dict[str, bool]:
        own = dict(type(self).CAPABILITIES)
        if not self.needs_lower:
            return own
        below = self._require().capabilities()
        merged = merge_capabilities(own, below)
        return merged if merged is not None else capability_set()

    def honoured_send_intents(self) -> frozenset[str] | None:
        return None

    def uses(self) -> frozenset[str]:
        """The ``delegation`` APIs the stack carries: those the transport at its bottom declared."""
        if self.needs_lower:
            return self._require().uses()
        return class_link_uses(type(self))

    def admission(self) -> Callable[[str], bool] | None:
        """Who may connect to the link below: a check of a verified peer's subject, or ``None`` for no opinion.

        A link that vets connections asks the layers above it (:func:`admission_of`), so the policy that checks
        messages is also the one that checks connections."""
        return None

    @property
    def carrier(self) -> Carrier:
        """What the protocol at or below this layer carries: its own ``CARRIER``, else the first one below."""
        if self.CARRIER is not None:
            return self.CARRIER
        return self._lower.carrier if self._lower is not None else NO_CARRIER

    async def peer_facts(self, envelope: Envelope) -> Mapping[str, Any]:
        """What the bottom of the stack knows of the peer ``envelope`` is addressed to, before it is sent."""
        return await self._lower.peer_facts(envelope) if self._lower is not None else {}

    @property
    def wraps_inbound(self) -> bool:
        """True when this layer changes what the layers above receive (it overrides ``serve``)."""
        return type(self).serve is not Layer.serve

    def start(self) -> None:
        if not self._started:
            self._started = True

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True

    def serve(self, handler: Handler) -> Handler:
        return handler

    async def asend(self, envelope: Envelope) -> Any:
        if type(self).send is not Layer.send:
            # a layer written sync: its ``send`` runs on the worker threads and reaches the layer below through
            # ``self._require().send(...)``, which hands the call back to the event loop
            warn_sync_plugin(self, "send", "asend")
            return await run_sync(self.send, envelope)
        if not self.needs_lower:
            raise StackError(f"{type(self).__name__} does not implement asend")
        return await self._require().asend(envelope)

    def send(self, envelope: Envelope) -> Any:
        """The sync view of :meth:`asend`, for a sync layer that sends down. Never call it from async code."""
        if not self.needs_lower:
            raise StackError(f"{type(self).__name__} does not implement send or asend")
        return await_on_loop(self._require().asend(envelope))
