#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The stack: owns its layers, bottom to top."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.library.standard.lib.comm.capabilities import merge_capabilities
from mas.library.standard.lib.stack import machines
from mas.library.standard.lib.stack.envelope import Envelope
from mas.library.standard.lib.stack.errors import StackError
from mas.library.standard.lib.stack.layer import Handler, Layer
from mas.library.standard.lib.stack.trace import child_traceparent
from mas.runtime.contracts.agent_comm import ambient_traceparent, bound_send_traceparent, current_span
from mas.runtime.driver.tables import Driven

# Whether the stack runs its layers' start and stop is the machine ``stack_lifecycle``, driven by the loop: E-STACK
# calls ``start_layers`` and ``stop_layers`` below, and tells the table how the start ended.
_LIFE = Driven(machines.LIFECYCLE, machines.TABLE)


class Stack:
    """Composes ``layers`` bottom to top and enters every call at the top.

    The stack has the overall view that no single layer has:

    * one lifecycle: ``start`` runs the layers bottom first, ``stop`` top first;
    * one capability view: the OR-merge of every layer;
    * one stamp: every send leaves with a child W3C ``traceparent``;
    * one inbound chain: ``serve(handler)`` wraps ``handler`` in every layer, top first,
      and gives the result to the bottom layer.
    """

    def __init__(self, layers: Sequence[Layer], *, untraced: str = "refuse") -> None:
        if untraced not in ("refuse", "report"):
            raise ValueError("untraced is 'refuse' or 'report'")
        self._untraced = untraced
        self._layers = list(layers)
        if not self._layers:
            raise ValueError("a stack requires at least one layer")
        for index, layer in enumerate(self._layers):
            if not isinstance(layer, Layer):
                raise TypeError(f"layer {index} ({type(layer).__name__}) is not a Layer")
        if self._layers[0].needs_lower:
            raise ValueError(f"the bottom layer ({type(self._layers[0]).__name__}) must be a transport")
        for index in range(1, len(self._layers)):
            layer = self._layers[index]
            if not layer.needs_lower:
                raise ValueError(f"layer {index} ({type(layer).__name__}) is a transport; only the first can be one")
            layer.bind(self._layers[index - 1])
        for index, layer in enumerate(self._layers):
            layer.bind_above(self._layers[index + 1 :])
        self._life: tuple[str, str] = ("no", "no")  # (started, stopped), the state of ``stack_lifecycle``

    def _step(self, event: str) -> None:
        self._life, _out, _ = _LIFE.fire(self._life, event, self, keep=self._keep)

    def _keep(self, state: tuple[str, str]) -> None:
        self._life = state

    @property
    def layers(self) -> tuple[Layer, ...]:
        return tuple(self._layers)

    @property
    def _top(self) -> Layer:
        return self._layers[-1]

    def bind(self, lower: Layer) -> None:
        """Hand ``lower`` to the bottom layer, for a bottom link that takes one."""
        self._layers[0].bind(lower)

    def capabilities(self) -> dict[str, bool]:
        merged = merge_capabilities(*(layer.capabilities() for layer in self._layers))
        return merged if merged is not None else {}

    @property
    def wraps_inbound(self) -> bool:
        """True when a layer above the bottom changes what an inbound request looks like."""
        return any(layer.wraps_inbound for layer in self._layers[1:])

    def serve(self, handler: Handler) -> Handler:
        """Build the inbound chain top to bottom and hand the result to the bottom layer.

        ``handler`` answers a request as the top of this stack sees it. Each
        layer, from the top down, wraps the handler of the layers above it;
        the bottom layer gets the outermost one. A transport keeps it; the
        default ``Layer.serve`` returns it unchanged.
        """
        chain = handler
        for layer in reversed(self._layers):
            chain = layer.serve(chain)
        return chain

    def start(self) -> None:
        """Start every layer, bottom first. A layer that fails to start stops the stack, then its error is raised."""
        self._step("start")

    def stop(self) -> None:
        """Stop every layer, top first. A layer that fails to stop does not keep the ones below it running:
        the first error is raised after the last layer stopped."""
        self._step("stop")

    def start_layers(self) -> None:
        """E-STACK: the ``start_layers`` command of ``stack_lifecycle``."""
        for layer in self._layers:
            layer.start()

    def stop_layers(self) -> None:
        """E-STACK: the ``stop_layers`` command of ``stack_lifecycle``."""
        first: Exception | None = None
        for layer in reversed(self._layers):
            try:
                layer.stop()
            except Exception as exc:
                first = first or exc
        if first is not None:
            raise first

    @staticmethod
    def _stamped(envelope: Envelope) -> Envelope:
        return envelope.with_(headers={"traceparent": child_traceparent(envelope.headers.get("traceparent"))})

    def _carries_headers(self) -> bool:
        """Whether the transport at the bottom declares that it carries headers (the trace rides in them)."""
        try:
            return "delegation.headers" in self._layers[0].uses()
        except Exception:  # a bottom that cannot say is read as carrying what it was always allowed to
            return True

    def _untraceable(self, envelope: Envelope) -> Envelope:
        """A transport that cannot carry the trace: the send is refused, or reported and sent without it.

        Only a send that belongs to a trace is concerned: a message with no context loses nothing."""
        if not (ambient_traceparent() or envelope.headers.get("traceparent")):
            return envelope
        if self._untraced == "refuse":
            raise StackError(
                f"provenance.not_carried: the link to {envelope.meta.get('target')!r} carries no headers, so the trace "
                "of this send cannot reach the receiver; the send is refused (untraced: report sends it, and says so)"
            )
        _report_untraced(envelope)
        return envelope.with_(drop_headers=("traceparent",))

    async def asend(self, envelope: Envelope) -> Any:
        if not self._carries_headers():
            return await self._top.asend(self._untraceable(envelope))
        stamped = self._stamped(envelope)
        with bound_send_traceparent(stamped.headers["traceparent"]):
            return await self._top.asend(stamped)


def _report_untraced(envelope: Envelope) -> None:
    """A transport event that says a send left without its trace: the break is visible, never silent."""
    import time

    from mas.runtime.schema.transport import INTERNAL, SOURCE_HOOK, TransportEvent
    from mas.runtime.transport.emit import emit_transport, is_enabled

    if not is_enabled():
        return
    emit_transport(
        TransportEvent(
            kind=INTERNAL,
            protocol="local",
            side="client",
            correlation_key=f"untraced:{envelope.meta.get('target')}",
            source=SOURCE_HOOK,
            timestamp=time.time(),
            session_id=str(envelope.meta.get("session") or ""),
            agent_id=str(envelope.meta.get("sender") or ""),
            attributes={
                "event": "provenance_not_carried",
                "target": str(envelope.meta.get("target") or ""),
                "reason": "the link declares no delegation.headers",
                "traceparent": ambient_traceparent(),
                "caused_by_span": current_span(),
            },
        )
    )
