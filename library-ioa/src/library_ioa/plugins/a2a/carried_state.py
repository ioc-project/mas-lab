#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Carried state over A2A: the binding of the contract to the protocol's own places, and nothing else.

The contract (``mas.runtime.boundary.agentcomm.carried``) knows no protocol. This module only says where its pieces go
in A2A: the extension is declared in the Agent Card (``capabilities.extensions``) and activated by the
``A2A-Extensions`` header; an offer, an accept, the fields and the proof travel in message metadata under
``<URI>/offer``, ``<URI>/accept``, ``<URI>/fields`` and ``<URI>/signature``. Everything here is a pure function of
dictionaries: no network, no SDK type. Values under these keys are untrusted until the contract admits them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.boundary.agentcomm.carried import (
    PROFILE,
    PROOF_KEY,
    UNNEGOTIATED,
    UNSUPPORTED,
    CarriedRefusal,
    Declaration,
    Field,
    Offer,
    Packet,
    Profile,
    Receiver,
)

EXTENSION_URI = "https://w3id.org/mas/ext/carried-state/v1"
OFFER_KEY = f"{EXTENSION_URI}/offer"
ACCEPT_KEY = f"{EXTENSION_URI}/accept"
FIELDS_KEY = f"{EXTENSION_URI}/fields"
SIGNATURE_KEY = f"{EXTENSION_URI}/signature"
EXTENSIONS_HEADER = "a2a-extensions"
KEYS = frozenset({OFFER_KEY, ACCEPT_KEY, FIELDS_KEY, SIGNATURE_KEY})


def activated(headers: Mapping[str, str]) -> bool:
    """True when the request names the extension in ``A2A-Extensions`` (a comma-separated list of URIs)."""
    for name, value in headers.items():
        if name.lower() == EXTENSIONS_HEADER:
            return EXTENSION_URI in {part.strip() for part in str(value).split(",")}
    return False


def activation_header() -> dict[str, str]:
    return {EXTENSIONS_HEADER: EXTENSION_URI}


def card_extension(declaration: Declaration, *, required: bool = False) -> dict[str, Any]:
    """The entry for the Agent Card's ``capabilities.extensions``: what this agent's tables take."""
    accepts: list[dict[str, Any]] = []
    for item in declaration.accepts:
        entry: dict[str, Any] = {"name": item.name, "type": item.type}
        if item.max:
            entry["max"] = item.max
        if item.values:
            entry["values"] = list(item.values)
        if item.required:
            entry["required"] = True
        if item.unverified:
            entry["unverified"] = True
        accepts.append(entry)
    return {
        "uri": EXTENSION_URI,
        "required": required,
        "params": {
            "accepts": accepts,
            "signing": {"algorithms": list(declaration.algorithms), "required": declaration.signing_required},
            "profile": PROFILE,
        },
    }


def declaration_from_card(card: Mapping[str, Any]) -> Declaration | None:
    """What the card declares, or None when it does not list the extension (the peer cannot take carried state)."""
    listed = (card.get("capabilities") or {}).get("extensions") or []
    for item in listed:
        if isinstance(item, Mapping) and item.get("uri") == EXTENSION_URI:
            params = item.get("params") or {}
            signing = params.get("signing") or {}
            fields = tuple(
                Field(
                    str(a["name"]),
                    str(a["type"]),
                    max=int(a.get("max") or 0),
                    values=tuple(a.get("values") or ()),
                    required=bool(a.get("required", False)),
                    unverified=bool(a.get("unverified", False)),
                )
                for a in params.get("accepts") or ()
                if isinstance(a, Mapping) and "name" in a and "type" in a
            )
            return Declaration(
                fields, tuple(str(x) for x in signing.get("algorithms") or ()), bool(signing.get("required", False))
            )
    return None


def profile_from_card(declaration: Declaration | None, offer: Offer) -> Profile:
    """Negotiation from the card alone (spec 8.2): the card is the accept. The same rule the receiver applies to an
    offer, so the two sides settle on one profile. A card without the extension refuses, ``carried.unsupported``."""
    if declaration is None:
        raise CarriedRefusal(UNSUPPORTED, "the peer's card does not list the carried-state extension")
    return Receiver("peer", declaration, None, False).accept_offer("card", offer)


def to_metadata(packet: Packet) -> dict[str, Any]:
    """The message metadata of a packet. The offer rides along each message, so the receiver can record the profile
    without a round trip (it recomputes the same answer from its own declaration)."""
    bag = packet.to_bag()
    proof = bag.pop(PROOF_KEY)
    offer = Offer(packet.profile.names, packet.profile.alg, packet.profile.profile)
    return {
        OFFER_KEY: {"names": list(offer.names), "alg": offer.alg, "profile": offer.profile},
        FIELDS_KEY: bag,
        SIGNATURE_KEY: proof,
    }


def offer_from_metadata(metadata: Mapping[str, Any]) -> Offer | None:
    raw = metadata.get(OFFER_KEY)
    if not isinstance(raw, Mapping):
        return None
    names = tuple(sorted(str(n) for n in raw.get("names") or ()))
    return Offer(names, str(raw.get("alg", "")), str(raw.get("profile", PROFILE)))


def bag_from_metadata(metadata: Mapping[str, Any], headers: Mapping[str, str]) -> dict[str, str | int]:
    """The carried bag of a received message, or ``{}`` when it carries none.

    Keys of the extension without the activating header are refused (``carried.unnegotiated``): a peer that did not
    name the extension did not negotiate it. A malformed value is refused ``carried.untrusted`` by the contract."""
    present = KEYS & set(metadata)
    if not present:
        return {}
    if not activated(headers):
        raise CarriedRefusal(UNNEGOTIATED, "carried state arrived without the extension being activated")
    fields = metadata.get(FIELDS_KEY)
    proof = metadata.get(SIGNATURE_KEY)
    if not isinstance(fields, Mapping) or not isinstance(proof, str):
        raise CarriedRefusal(UNNEGOTIATED, "carried state arrived without its fields and proof")
    return {**{str(k): _whole(v) for k, v in fields.items()}, PROOF_KEY: proof}


def _whole(value: Any) -> Any:
    """A2A metadata is a protobuf Struct, which has one number type (a float): a whole number comes back as ``300.0``.
    It is the number that was sent, so it is given back as an int; any other float stays and is refused by the
    contract, which has no float."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def carried_gate(host: Any, agent_id: str) -> Any:
    """An inbound wrapper for the A2A HTTP server (``build_app(inbound=...)``): a request that carries the extension
    is admitted through the receiving host's door (the offer settled, the proof and signature checked, the fields
    handed to the owning tables) before the SDK sees it; a refusal answers 400 with its code and runs nothing. A request
    that carries none goes through unchanged. The sender is the identity a layer above verified (``meta['sender']``,
    else the verified ``owner``), never anything the message says; with none the packet cannot be authentic."""
    from starlette.responses import JSONResponse

    def wrap(handler: Any) -> Any:
        async def gate(envelope: Any) -> Any:
            try:
                bag = bag_from_metadata(envelope.meta.get("metadata") or {}, envelope.headers)
                if bag:
                    sender = str(envelope.meta.get("sender") or envelope.meta.get("owner") or "")
                    offer = offer_from_metadata(envelope.meta["metadata"])
                    if offer is not None:
                        host.accept_offer(agent_id, sender, offer)
                    host.admit_carried(sender, agent_id, bag)
            except CarriedRefusal as refused:
                return JSONResponse(status_code=400, content={"error": {"code": refused.code}})
            return await handler(envelope)

        return gate

    return wrap
