#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send API seam: what the model sees of the communication layer. Types, the address view and the lookup.

``send`` is one primitive for Python, patterns and plugins. A *send API* is the part of it the model gets as tools.
It is a plugin (type ``send_api``), so an agent can be given the generic ``send``, one ``delegate_to_<id>`` per peer,
or both, and a send API the user wrote, without the primitive knowing.

The *address view* is who the agent can see: its neighbors (the peers it declares and the groups it can address).
A send API lists tools from the view, and a send to an address outside the view is refused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mas.runtime.boundary.delegation.policy import (
    delegation_style,
    reachable_peers,
    unavailable_peers,
)

SEND_API_TYPE = "send_api"
# A call whose address is not written by the model: the socket it came through already binds it.
SENDER = "@sender"  # the address the message that started this turn came from (the user's mailbox when none)
ONLY = "@only"  # the one address of a point-to-point view
DEFAULT_SEND_API = "delegate_to"


class SendApiError(ValueError):
    """A send API or its parameters do not fit."""


@dataclass(frozen=True)
class Call:
    """A model's tool call as a ``send``: where, what and with which intent.

    ``target`` is an address, or ``SENDER`` / ``ONLY`` when the socket binds it (a bound socket: ``delegate_to_<id>``,
    ``send_to_<id>``, ``reply``, a ``send`` over a view of one address). An unbound socket (``send(to, ...)`` over a
    view of several addresses) leaves the address to the model.
    ``ends`` marks a call that ends the turn: this send passes the token.
    """

    target: str
    message: str
    intent: str
    ends: bool = False  # this send ends the turn (the end marker); an empty target ends it with no one named
    service: str = ""  # the service of the receiving node, like a port; empty is the default (the agent)


@dataclass(frozen=True)
class AddressView:
    """The addresses of interest of one agent: its available neighbors and the groups it can address.

    ``others`` are the other agents of the run that are not peers and ``generated`` the groups a ``count`` entry or a
    topology shape made: a send API entry offers them only when its ``peers`` or ``groups`` ask for them.
    """

    peers: tuple[str, ...] = ()
    groups: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    descriptions: Mapping[str, str] = field(default_factory=dict)
    others: tuple[str, ...] = ()
    generated: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def addresses(self) -> tuple[str, ...]:
        return (*self.peers, *self.groups)


def neighbors(
    manifest: Mapping[str, Any] | None, *, agent_id: str = "", descriptions: Mapping[str, str] | None = None
) -> AddressView:
    """The default view: the declared peers that are available now, and the groups the agent can address."""
    spec = (manifest or {}).get("spec") or {}
    gone = unavailable_peers(spec)
    peers = tuple(p for p in reachable_peers(manifest, agent_id=agent_id) if p not in gone)
    communication = spec.get("communication")
    declared = communication.get("groups") if isinstance(communication, Mapping) else None
    listed = communication.get("generated_groups") if isinstance(communication, Mapping) else None
    made = {str(g) for g in listed or ()}
    groups: dict[str, tuple[str, ...]] = {}
    generated: dict[str, tuple[str, ...]] = {}
    for name, raw in (declared if isinstance(declared, Mapping) else {}).items():
        if members := tuple(m for m in map(str, raw or ()) if m in peers):
            (generated if str(name) in made else groups)[str(name)] = members
    return AddressView(peers, groups, {str(k): str(v) for k, v in (descriptions or {}).items() if v}, (), generated)


class SendApi(Protocol):
    """A ``send_api`` plugin. ``kind`` names it; the three methods are all the runtime asks of it."""

    kind: str

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """The tools this send API offers for ``view``: ``{name, description, parameters, semantics}`` each."""
        ...

    def owns(self, name: str) -> bool:
        """True when ``name`` is one of the tool names this send API executes, offered or not."""
        ...

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        """The ``send`` a call of ``name`` stands for, or the refusal text to hand back to the model."""
        ...

    def select(self, view: AddressView) -> AddressView:
        """``view`` restricted to the addresses this send API offers."""
        ...

    def answer(self, name: str, arguments: Mapping[str, Any], view: AddressView) -> str | None:
        """The text answer of a call that reads the view and sends nothing (a roster); ``None`` for a send."""
        ...


def parse_send_api(spec: Mapping[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """``(kind, params)`` per send API of ``spec.communication.send_api``: a name or ``{type, ...params}`` each.

    With no ``send_api`` the agent gets the ``delegate_to`` send API, unless ``behavior.delegation_style`` is
    ``none``, which offers the model no tool. Raises :class:`SendApiError` for anything else.
    """
    spec = spec or {}
    communication = spec.get("communication")
    raw = communication.get("send_api") if isinstance(communication, Mapping) else None
    if raw is None:
        return [] if delegation_style({"spec": spec}) == "none" else [(DEFAULT_SEND_API, {})]
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        raise SendApiError("communication.send_api is a list of send API names or {type, ...params}")
    out: list[tuple[str, dict[str, Any]]] = []
    for item in raw:
        if item == "$add":  # the MAS rows go here; a lone agent has none
            continue
        if isinstance(item, str) and item.strip():
            out.append((item.strip(), {}))
        elif isinstance(item, Mapping) and isinstance(item.get("type"), str) and item["type"].strip():
            out.append((item["type"].strip(), {k: v for k, v in item.items() if k != "type"}))
        else:
            raise SendApiError(f"a send API is a name or {{type, ...params}}, got {item!r}")
    return out


def build_send_api(spec: Mapping[str, Any] | None) -> list[SendApi]:
    """The installed send APIs an agent's spec names. Raises :class:`SendApiError`."""
    from mas.runtime.registry import PluginUnavailable, get_registry

    built: list[SendApi] = []
    for kind, params in parse_send_api(spec):
        info = get_registry().resolve_by_type(SEND_API_TYPE, kind)
        if info is None:
            raise SendApiError(f"{kind!r} is not an installed send_api plugin")
        try:
            built.append(info.load_class()(params))
        except PluginUnavailable as exc:
            raise SendApiError(f"api {kind!r} is not available: {exc}") from exc
    names = [n for api in built if (n := getattr(api, "tool_name", ""))]
    if len(names) != len(set(names)):
        raise SendApiError(f"two send APIs offer the same tool name (set `name`): {sorted(names)}")
    return built
