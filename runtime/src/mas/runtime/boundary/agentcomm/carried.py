#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The carried-state contract: state that travels between agents, negotiated, signed, refused when untrusted.

This module is the transport-neutral contract (the spec's sections 3 to 7). It knows no protocol: a binding (A2A or
another) maps :class:`Offer`, :class:`Profile` and :class:`Packet` to what its protocol carries, and a link claims the
capabilities ``negotiate`` and ``carries`` only when its binding does. Nothing here imports a protocol or a crypto
library: signing is behind :class:`Signer` and :class:`Verifier`, and an edge's key reference is resolved at run time by
an optional :class:`KeyStore` (off by default: with none, a required key refuses the send).

The flow of one exchange::

    receiver  = Receiver("researcher", Declaration(accepts=[Field("budget.slice", "nat", max=1000)], ...), verifier)
    sender    = Sender("planner", signer)
    offer     = sender.offer(["budget.slice"])
    profile   = sender.settle(offer, receiver.accept_offer("planner", offer))   # negotiation: N1 to N3
    packet    = sender.prepare("researcher", {"budget.slice": 300}, profile, message_id="m1")
    admitted  = receiver.admit("planner", packet)                               # signature first, then the fields

Every failure is a :class:`CarriedRefusal` with one of the typed codes of :data:`CODES`, and changes nothing on the
receiving side. Events name the field and the outcome, never a value (:attr:`Receiver.events`).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from mas.runtime.boundary.agentcomm.protocol import AgentCommError, current_span, current_trace

PROFILE = "mas-carried/1"
#: The one reserved key of a carried bag: the sealed proof of the other keys (a JSON text). It is not a field name.
PROOF_KEY = "@proof"

UNKNOWN_FIELD = "carried.unknown_field"
OUT_OF_RANGE = "carried.out_of_range"
UNTRUSTED = "carried.untrusted"
MISSING = "carried.missing"
REJECTED = "carried.rejected"
UNSUPPORTED = "carried.unsupported"
UNNEGOTIATED = "carried.unnegotiated"
KEY_MISSING = "carried.key_missing"
CODES = (UNKNOWN_FIELD, OUT_OF_RANGE, UNTRUSTED, MISSING, REJECTED, UNSUPPORTED, UNNEGOTIATED, KEY_MISSING)


class CarriedRefusal(AgentCommError):
    """A carried message that must not leave or must not be taken. ``code`` is one of :data:`CODES`; ``why`` names the
    field or the check, and never a value that is not a declared symbol or bounded number."""

    def __init__(self, code: str, why: str) -> None:
        assert code in CODES, code
        super().__init__(f"{code}: {why}")
        self.code, self.why = code, why


@dataclass(frozen=True)
class Field:
    """A carried field a receiver takes: ``nat`` (a whole number up to ``max``) or ``symbol`` (one of ``values``).
    ``required``: a message with carried state and without it is refused. ``unverified``: the owning table treats the
    value as unverified (it can only make the agent stricter), so an unsigned hop may carry it."""

    name: str
    type: str = "nat"
    max: int = 0
    values: tuple[str, ...] = ()
    required: bool = False
    unverified: bool = False


def check_value(field_: Any, value: Any) -> str | None:
    """Why ``value`` may not travel as this field (any object with ``type``, ``max`` and ``values``), or ``None``."""
    if field_.type == "nat":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return f"{value!r} is not a whole number >= 0"
        if value > field_.max:
            return f"{value} is over the maximum {field_.max}"
        return None
    if value not in field_.values:
        return f"{value!r} is not one of {list(field_.values)}"
    return None


@dataclass(frozen=True)
class Declaration:
    """What a receiver takes (the Agent Card in A2A): the fields, the signing algorithms it can verify, and whether it
    takes carried state only in a signed message."""

    accepts: tuple[Field, ...] = ()
    algorithms: tuple[str, ...] = ()
    signing_required: bool = False


@dataclass(frozen=True)
class Offer:
    """The sender names what it will send and the algorithm it will sign with (empty: it will not sign)."""

    names: tuple[str, ...]
    alg: str = ""
    profile: str = PROFILE


@dataclass(frozen=True)
class Profile:
    """The negotiated profile, recorded by both sides and bound into every signature (N2)."""

    names: tuple[str, ...]
    alg: str = ""
    signed: bool = False
    profile: str = PROFILE

    def to_dict(self) -> dict[str, Any]:
        return {"names": sorted(self.names), "alg": self.alg, "signed": self.signed, "profile": self.profile}

    @staticmethod
    def from_dict(data: Mapping[str, Any]) -> Profile:
        return Profile(
            tuple(sorted(str(n) for n in data.get("names") or ())),
            str(data.get("alg", "")),
            bool(data.get("signed", False)),
            str(data.get("profile", PROFILE)),
        )


@dataclass(frozen=True)
class Packet:
    """What crosses one hop: the fields and their seal. A binding maps it to its own keys (A2A: metadata)."""

    fields: Mapping[str, str | int]
    profile: Profile
    message_id: str
    recipient: str
    expires: int
    context_id: str = ""
    kid: str = ""
    signature: str = ""

    def to_bag(self) -> dict[str, str | int]:
        """The carried bag a link keeps whole: the fields, and one ``@proof`` entry holding everything else."""
        proof = {
            "profile": self.profile.to_dict(),
            "message_id": self.message_id,
            "recipient": self.recipient,
            "expires": self.expires,
            "context_id": self.context_id,
            "kid": self.kid,
            "signature": self.signature,
        }
        return {**self.fields, PROOF_KEY: canonical(proof).decode()}

    @staticmethod
    def from_bag(bag: Mapping[str, Any]) -> Packet:
        """The packet of a bag; a bag with no (or an unreadable) proof is refused, never read as plain fields."""
        raw = bag.get(PROOF_KEY)
        try:
            proof = json.loads(raw) if isinstance(raw, str) else None
            if not isinstance(proof, dict):
                raise ValueError
            return Packet(
                {k: v for k, v in bag.items() if k != PROOF_KEY},
                Profile.from_dict(proof["profile"]),
                str(proof["message_id"]),
                str(proof["recipient"]),
                int(proof["expires"]),
                str(proof.get("context_id", "")),
                str(proof.get("kid", "")),
                str(proof.get("signature", "")),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise CarriedRefusal(UNTRUSTED, "the carried state has no readable proof") from exc


def canonical(value: Any) -> bytes:
    """The canonical JSON of ``value`` (RFC 8785) for the values carried here: objects, arrays, strings and whole
    numbers. Keys are sorted, nothing is padded. Field names are ASCII, so code-point order is the order the RFC wants;
    a float or a non-ASCII key is refused rather than serialised another way."""

    def walk(item: Any) -> Any:
        if isinstance(item, Mapping):
            if any(not isinstance(k, str) or not k.isascii() for k in item):
                raise ValueError("canonical JSON here takes ASCII keys")
            return {k: walk(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [walk(v) for v in item]
        if isinstance(item, float):
            raise ValueError("canonical JSON here takes whole numbers, not floats")
        return item

    return json.dumps(walk(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def signing_input(packet: Packet, sender: str) -> bytes:
    """The bytes that are signed: fields, negotiated profile, message id, context id, recipient, expiry and sender."""
    return canonical(
        {
            "fields": dict(packet.fields),
            "profile": packet.profile.to_dict(),
            "message_id": packet.message_id,
            "context_id": packet.context_id,
            "recipient": packet.recipient,
            "expires": packet.expires,
            "sender": sender,
        }
    )


@runtime_checkable
class Negotiates(Protocol):
    """A link that can settle a profile with its peer (the one call a link adds to the contract)."""

    async def anegotiate(self, target_agent_id: str, sender: str, offer: Offer) -> Profile: ...


@runtime_checkable
class Signer(Protocol):
    """Signs bytes for one key. An adaptation layer brings a real one (EdDSA); the testkit brings an in-process one."""

    alg: str
    kid: str

    def sign(self, payload: bytes) -> str: ...


@runtime_checkable
class Verifier(Protocol):
    """Says who signed: the identity bound to ``kid`` when ``signature`` is valid over ``payload`` for ``alg``, else
    ``None``. The receiver then requires that identity to be the sender the protocol authenticated."""

    def verify(self, kid: str, alg: str, payload: bytes, signature: str) -> str | None: ...


@runtime_checkable
class KeyStore(Protocol):
    """Resolves the key reference an edge names (``signing.key`` of a peer) to the signer of that key, at run time.

    The reference is a name, never key material; the store belongs to the deployment and is optional: an edge that
    names a key and has no store is checked to name one, not to resolve (see :func:`edge_signer`)."""

    def signer(self, ref: str) -> Signer | None:
        """The signer of ``ref``, or ``None`` when the store does not hold it."""


def edge_signer(store: KeyStore | None, signing: Mapping[str, Any] | None) -> Signer | None:
    """The signer an edge needs, from its ``signing`` declaration: ``None`` when the edge does not require signing.

    A key that is required and cannot be resolved (no store, no key named, a name the store does not hold) refuses the
    send with ``carried.key_missing`` before anything leaves, naming the reference and never a value."""
    if not signing or signing.get("required") is not True:
        return None
    ref = str(signing.get("key") or "").strip()
    if not ref:
        raise CarriedRefusal(KEY_MISSING, "signing is required and the edge names no key")
    found = store.signer(ref) if store is not None else None
    if found is None:
        why = "no key store was given" if store is None else "the key store does not hold it"
        raise CarriedRefusal(KEY_MISSING, f"the key `{ref}` cannot be resolved: {why}")
    return found


def provenance_row(event: str, packet: Packet) -> dict[str, Any]:
    """What a hop of carried state leaves for the chain: the trace and the cause span of the message that carries it,
    and the digest of the packet's signature (never a field value, never the signature itself), so the packets of a
    chain of delegations can be followed from one file: the digest a sender sealed is the digest a receiver admitted."""
    row: dict[str, Any] = {
        "event": event,
        "message_id": packet.message_id,
        "names": sorted(packet.fields),
        "signature": hashlib.sha256(packet.signature.encode("utf-8")).hexdigest()[:16] if packet.signature else "",
    }
    trace = current_trace()
    if trace:
        row["trace_id"] = trace
        if current_span():
            row["parent_span_id"] = current_span()
    return row


class ReplayGuard:
    """A message id is taken at most once within its expiry (CS-5)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._seen: dict[tuple[str, str], int] = {}

    def fresh(self, sender: str, message_id: str) -> bool:
        now = self._clock()
        self._seen = {k: exp for k, exp in self._seen.items() if exp >= now}
        return (sender, message_id) not in self._seen

    def take(self, sender: str, message_id: str, expires: int) -> None:
        self._seen[(sender, message_id)] = expires


class Sender:
    """The sending runtime's half: offer, settle the negotiation, prepare a packet. Only this half writes a carried
    field, from the state of a table (CS-1): nothing here takes a value from a caller or a model."""

    def __init__(
        self,
        agent_id: str,
        signer: Signer | None = None,
        *,
        clock: Callable[[], float] = time.time,
        ttl_s: int = 60,
    ) -> None:
        self.agent_id, self.signer, self._clock, self.ttl_s = agent_id, signer, clock, ttl_s
        self.provenance: list[dict[str, Any]] = []  # one row for each packet sealed (see :func:`provenance_row`)

    @classmethod
    def for_edge(
        cls, agent_id: str, signing: Mapping[str, Any] | None, store: KeyStore | None = None, **kwargs: Any
    ) -> Sender:
        """A sender whose signer is the key the edge names, resolved now: a send that needs a key it cannot resolve is
        refused here, not part-way (:func:`edge_signer`)."""
        return cls(agent_id, edge_signer(store, signing), **kwargs)

    def offer(self, names: Iterable[str]) -> Offer:
        return Offer(tuple(sorted(set(names))), self.signer.alg if self.signer else "")

    def settle(self, offer: Offer, accepted: Profile) -> Profile:
        """The profile both sides keep. No silent downgrade (N1): a name the receiver did not accept, or a signature the
        receiver needs and this sender cannot make, refuses the send before anything leaves."""
        lost = sorted(set(offer.names) - set(accepted.names))
        if lost:
            raise CarriedRefusal(UNSUPPORTED, f"the receiver does not accept {lost}")
        if offer.profile != accepted.profile:
            raise CarriedRefusal(UNSUPPORTED, "the two sides settled on different profiles")
        if accepted.signed and (self.signer is None or self.signer.alg != accepted.alg):
            raise CarriedRefusal(UNSUPPORTED, "the receiver needs a signature this sender cannot make")
        return accepted

    def prepare(
        self,
        recipient: str,
        fields: Mapping[str, str | int],
        profile: Profile,
        *,
        message_id: str,
        context_id: str = "",
    ) -> Packet:
        outside = sorted(set(fields) - set(profile.names))
        if outside:
            raise CarriedRefusal(UNSUPPORTED, f"{outside} are not in the negotiated profile")
        packet = Packet(dict(fields), profile, message_id, recipient, int(self._clock()) + self.ttl_s, context_id)
        if profile.signed:
            assert self.signer is not None  # settle() refused a profile this sender cannot sign
            signature = self.signer.sign(signing_input(packet, self.agent_id))
            packet = Packet(**{**packet.__dict__, "kid": self.signer.kid, "signature": signature})
        self.provenance.append(provenance_row("sealed", packet))
        return packet


@dataclass(frozen=True)
class Admitted:
    """What a receiver hands to the tables: the fields, and whether their origin was verified (a signature, or a
    channel that is trusted). Unverified fields may only make the agent stricter."""

    fields: Mapping[str, str | int]
    verified: bool
    sender: str


@dataclass
class Receiver:
    """The receiving runtime's half: it settles the negotiation, then checks every packet (the signature first) before a
    field reaches a table. ``trusted`` says the hop is a channel that is already authenticated (one process).

    ``events`` records ``(outcome, names)`` for every packet: names and codes, never values (CS-8)."""

    agent_id: str
    declaration: Declaration
    verifier: Verifier | None = None
    trusted: bool = False
    clock: Callable[[], float] = time.time
    events: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    provenance: list[dict[str, Any]] = field(default_factory=list)  # one row for each packet (:func:`provenance_row`)
    _profiles: dict[str, Profile] = field(default_factory=dict)
    _guard: ReplayGuard | None = None

    def __post_init__(self) -> None:
        self._guard = ReplayGuard(self.clock)

    @property
    def signed_needed(self) -> bool:
        return self.declaration.signing_required or not self.trusted

    def accept_offer(self, sender: str, offer: Offer) -> Profile:
        """Answer an offer with the subset taken and the strictest signing both sides allow; record it (N3)."""
        if offer.profile != PROFILE:
            raise CarriedRefusal(UNSUPPORTED, f"profile {offer.profile!r} is not {PROFILE!r}")
        taken = {f.name for f in self.declaration.accepts}
        names = tuple(sorted(n for n in offer.names if n in taken))
        signed = self.signed_needed
        if signed and (not offer.alg or offer.alg not in self.declaration.algorithms):
            raise CarriedRefusal(UNSUPPORTED, "no signing algorithm both sides share")
        profile = Profile(names, offer.alg if signed else "", signed)
        self._profiles[sender] = profile
        return profile

    def profile_of(self, sender: str) -> Profile | None:
        return self._profiles.get(sender)

    def admit(self, sender: str, packet: Packet) -> Admitted:
        try:
            admitted = self._admit(sender, packet)
        except CarriedRefusal as exc:
            self.events.append((exc.code, tuple(sorted(packet.fields))))
            self.provenance.append(provenance_row(exc.code, packet))
            raise
        self.events.append(("admitted", tuple(sorted(packet.fields))))
        self.provenance.append(provenance_row("admitted", packet))
        return admitted

    def _admit(self, sender: str, packet: Packet) -> Admitted:
        profile = self._profiles.get(sender)
        if profile is None:
            raise CarriedRefusal(UNNEGOTIATED, f"nothing was negotiated with {sender}")
        if packet.profile != profile:
            raise CarriedRefusal(UNTRUSTED, "the profile of the message is not the one negotiated")
        if packet.recipient != self.agent_id:
            raise CarriedRefusal(UNTRUSTED, "the message is for another recipient")
        if self.clock() > packet.expires:
            raise CarriedRefusal(UNTRUSTED, "the message has expired")
        assert self._guard is not None
        if not self._guard.fresh(sender, packet.message_id):
            raise CarriedRefusal(UNTRUSTED, "the message id was already taken")
        declared = {f.name: f for f in self.declaration.accepts}
        verified = self._origin(sender, packet, profile, declared)
        for name, value in packet.fields.items():
            if name not in declared or name not in profile.names:
                raise CarriedRefusal(UNKNOWN_FIELD, f"{name}: no table of {self.agent_id} owns it")
            bad = check_value(declared[name], value)
            if bad:
                raise CarriedRefusal(OUT_OF_RANGE, f"{name}: {bad}")
        gone = sorted(n for n, f in declared.items() if f.required and n not in packet.fields)
        if gone:
            raise CarriedRefusal(MISSING, f"{gone[0]}: the receiver requires it")
        self._guard.take(sender, packet.message_id, packet.expires)
        return Admitted(dict(packet.fields), verified, sender)

    def _origin(self, sender: str, packet: Packet, profile: Profile, declared: Mapping[str, Field]) -> bool:
        """Whether the fields are authentic: signed by the authenticated sender (CS-4), or on a trusted channel.
        An unsigned hop is taken only when signing is not required and every field is one the table treats as
        unverified."""
        if profile.signed:
            if self.verifier is None or not packet.signature:
                raise CarriedRefusal(UNTRUSTED, "the message is not signed")
            try:
                payload = signing_input(packet, sender)
            except ValueError as exc:  # a value canonical JSON does not take (a float) cannot have been signed
                raise CarriedRefusal(UNTRUSTED, "the carried values cannot be read for verification") from exc
            who = self.verifier.verify(packet.kid, profile.alg, payload, packet.signature)
            if who is None or who != sender:
                raise CarriedRefusal(UNTRUSTED, "the signature is not the sender's")
            return True
        if self.trusted:
            return True
        if all(declared[n].unverified for n in packet.fields if n in declared):
            return False
        raise CarriedRefusal(UNTRUSTED, "an unsigned hop may carry only fields the table treats as unverified")
