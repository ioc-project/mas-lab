#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``agentbridge`` scheme: what the AGNTCY agentbridge adds to a ``did:key`` identity.

Everything here is that project's convention, not a standard:

- the ``POLIS-DID-PROOF/1`` signed-message envelope put in front of a task;
- the ``POLIS-AGENT-BINDING/1`` certificate that says which human an agent belongs to;
- the ``a2a-dst-did`` message metadata;
- the SLIM app token with ``aud`` ``polis-slim-did-jwt/v1``.

The key and the plain DID-JWT are the generic ``did-key`` scheme, which this one extends. Like it, this scheme only
proves who signed; who may call is an authorization policy.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, NamedTuple

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mas.library.standard.lib.identity.contract import (
    Evidence,
    IdentityError,
    Inbound,
    PresentRequest,
    Verified,
)
from mas.runtime.secrets import current_resolver

from library_ioa.plugins.identity.did_key import (
    DidKey,
    b64,
    did_of,
    inbound_now,
    public_key_of,
    unb64,
)
from library_ioa.plugins.identity.slim_identity import SlimIdentity

PROOF_MAGIC = b"POLIS-DID-PROOF/1"  # the signed-message envelope of the agentbridge, put in front of a task
PROOF_MAX = 1 << 20
FRESH = 300  # seconds either side of the sealed time
BINDING_MAGIC = b"POLIS-AGENT-BINDING/1"  # the agentbridge certificate that says whose agent a did is
BINDING_MAX = 4096
BINDING_LINE_MAX = 1024
BINDING_TTL = 300  # seconds a binding issued at seal time is valid
BINDING_NAME = "mas-lab"
BINDING_MAX_TTL = 7 * 86400  # a certificate is not revocable: one that expires later than this is refused
_BINDING_NAME = re.compile(r"[A-Za-z0-9._:@/ -]{1,64}")
JTI_MAX = 128  # characters of a seal's nonce
SEEN_MAX = 100_000  # nonces kept; a full cache refuses new seals until old ones age out


def load_human_key(text: str, passphrase: str = "") -> Ed25519PrivateKey:
    """The Ed25519 key of an OpenSSH private key. ``ValueError`` when it is anything else, encrypted without the
    passphrase, or given a wrong one."""
    try:
        key = serialization.load_ssh_private_key(str(text).strip().encode(), password=passphrase.encode() or None)
    except UnsupportedAlgorithm:  # an encrypted key needs the bcrypt package
        raise ValueError("cannot read an encrypted key") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("not an Ed25519 key")
    return key


def human_did(text: str, passphrase: str = "") -> str:
    """The ``did:key`` of an OpenSSH Ed25519 private key: what a policy lists (``humans``) to admit its agents."""
    return did_of(load_human_key(text, passphrase))


class Binding(NamedTuple):
    human: str
    agent: str
    name: str
    not_after: int


def _binding_message(human: str, agent: str, name: str, not_after: int) -> bytes:
    return b"".join(b"\0" + part.encode() for part in (BINDING_MAGIC.decode(), human, agent, name, str(not_after)))[1:]


def issue_binding(human: Ed25519PrivateKey, agent: str, name: str, not_after: int) -> bytes:
    """The certificate in which ``human`` says ``agent`` (a ``did:key``) is its agent ``name`` until ``not_after``."""
    public_key_of(agent)
    lines = [did_of(human), agent, name, str(int(not_after))]
    if any(not line or "\n" in line or len(line) > BINDING_LINE_MAX for line in lines) or not _BINDING_NAME.fullmatch(
        name
    ):
        raise ValueError("bad binding field")
    sig = b64(human.sign(_binding_message(*lines[:3], int(not_after))))
    return b"\n".join([BINDING_MAGIC, *(line.encode() for line in lines), sig.encode()])


def looks_like_binding(data: bytes) -> bool:
    return data.startswith(BINDING_MAGIC + b"\n")


def split_binding(data: bytes) -> tuple[bytes, bytes]:
    """``(certificate, rest)`` of bytes that start with a certificate: the magic line and five fields."""
    if not looks_like_binding(data):
        raise ValueError("not a binding")
    parts = data[: BINDING_MAX + 2].split(b"\n", 6)
    if len(parts) != 7:
        raise ValueError("binding is truncated or too large")
    cert = b"\n".join(parts[:6])
    if len(cert) > BINDING_MAX:
        raise ValueError("binding is truncated or too large")
    return cert, data[len(cert) + 1 :]


def verify_binding(cert: bytes, now: float) -> Binding:
    """The ``Binding`` of a certificate whose signature holds under the human did it names and that has not
    expired. ``ValueError`` otherwise."""
    if len(cert) > BINDING_MAX:
        raise ValueError("binding too large")
    parts = cert.split(b"\n")
    if len(parts) != 6 or parts[0] != BINDING_MAGIC or any(len(p) > BINDING_LINE_MAX for p in parts):
        raise ValueError("not a binding")
    try:
        human, agent, name, expiry, sig = (p.decode() for p in parts[1:])
        not_after = int(expiry)
        if str(not_after) != expiry:
            raise ValueError("bad expiry")
        public_key_of(human).verify(unb64(sig), _binding_message(human, agent, name, not_after))
    except (UnicodeDecodeError, binascii.Error, InvalidSignature):
        raise ValueError("binding does not verify") from None
    if int(now) > not_after:
        raise ValueError("binding expired")
    if not_after > now + BINDING_MAX_TTL or not _BINDING_NAME.fullmatch(name):
        raise ValueError("binding outlives the limit or has a bad name")
    public_key_of(agent)
    return Binding(human, agent, name, not_after)


def looks_like_proof(data: bytes) -> bool:
    return data.startswith(PROOF_MAGIC + b"\n")


class SeenNonces:
    """The one-time nonces of the seals a scheme has opened, ``(sender did, jti)`` to the time seen, oldest first.

    Bounded: an entry goes once it is older than twice ``FRESH`` (a seal that old is stale anyway), and when
    ``SEEN_MAX`` are kept a new seal is refused. Kept in memory: a restart forgets them, so a seal still fresh at
    the restart can be opened a second time. Safe to call from several threads.
    """

    def __init__(self, limit: int = SEEN_MAX) -> None:
        self._limit = limit
        self._times: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._times)

    def check(self, did: str, jti: str, now: float) -> None:
        """``ValueError`` when the nonce was seen or the cache is full. Writes nothing."""
        with self._lock:
            self._check(did, jti, now)

    def spend(self, did: str, jti: str, now: float) -> None:
        """Remember the nonce. ``ValueError`` when it was seen, or the cache is full."""
        with self._lock:
            self._check(did, jti, now)
            self._times[(did, jti)] = now

    def _check(self, did: str, jti: str, now: float) -> None:
        while self._times and now - next(iter(self._times.values())) > 2 * FRESH:
            self._times.popitem(last=False)
        if (did, jti) in self._times:
            raise ValueError("replay")
        if len(self._times) >= self._limit:
            raise ValueError("too many seals in the window")


def seal(key: Ed25519PrivateKey, audience: str, body: bytes, now: float, jti: str = "", binding: bytes = b"") -> bytes:
    """``body`` for one delivery to ``audience`` (a did, never empty), signed by ``key``: one nonce, the time, the
    target. A ``binding`` certificate goes in front of the body, inside the signed part."""
    if not audience:
        raise ValueError("a seal needs an audience")
    if binding:
        body = binding + b"\n" + body
    sealed = {
        "jti": jti or str(uuid.uuid4()),
        "iat": int(now),
        "aud": audience,
        "body": base64.b64encode(body).decode(),
    }
    payload = json.dumps(sealed, separators=(",", ":")).encode()
    if len(payload) > PROOF_MAX:
        raise ValueError("payload too large")
    did = did_of(key)
    sig = key.sign(PROOF_MAGIC + b"\0" + did.encode() + b"\0" + payload)
    return PROOF_MAGIC + b"\n" + did.encode() + b"\n" + b64(sig).encode() + b"\n" + payload


def read_seal(data: bytes, self_did: str, now: float, seen: SeenNonces) -> tuple[str, bytes, str, str]:
    """``(sender did, body, human did, nonce)`` of an envelope: signature, age, target, and a nonce not in ``seen``.
    Nothing is written to ``seen``: the caller spends the nonce (``seen.spend``) once it accepted the sender. Any key
    can seal; whether the sender may call is for a policy. The envelope must name ``self_did``
    as its audience (an empty ``self_did`` skips that check). A binding in front of the body must verify and name
    the sender; its human is returned (empty when there is none). ``ValueError`` for anything else."""
    head = data.split(b"\n", 3)
    if len(head) != 4 or head[0] != PROOF_MAGIC or len(head[3]) > PROOF_MAX:
        raise ValueError("not a DID proof")
    try:
        did = head[1].decode()
        try:
            public_key_of(did).verify(unb64(head[2].decode()), PROOF_MAGIC + b"\0" + head[1] + b"\0" + head[3])
        except (InvalidSignature, binascii.Error):
            raise ValueError("forged DID") from None
        sealed = json.loads(head[3])
        jti, iat, aud = sealed["jti"], sealed["iat"], sealed["aud"]
        if (
            not (type(jti) is str and type(iat) is int and type(aud) is str)
            or len(jti) > JTI_MAX
            or abs(now - iat) > FRESH
        ):
            raise ValueError("stale or malformed seal")
        if self_did and aud != self_did:
            raise ValueError("addressed to another agent")
        body = base64.b64decode(sealed["body"], validate=True)
    except (TypeError, KeyError, AttributeError):  # a signed envelope that is not the shape of a seal
        raise ValueError("malformed seal") from None
    human = ""
    if looks_like_binding(body):
        cert, body = split_binding(body)
        bound = verify_binding(cert, now)
        if bound.agent != did:
            raise ValueError("binding is for another agent")
        human = bound.human
    seen.check(did, jti, now)
    return did, body, human, jti


def open_seal(data: bytes, self_did: str, now: float, seen: SeenNonces) -> tuple[str, bytes, str]:
    """:func:`read_seal`, then the nonce is spent in ``seen``: ``(sender did, body, human did)``."""
    did, body, human, jti = read_seal(data, self_did, now, seen)
    seen.spend(did, jti, now)
    return did, body, human


#: ``Evidence.meta`` key under which the scheme asks the A2A layer for extra message metadata (a map).
MESSAGE_METADATA_META = "a2a/message-metadata"
#: The message metadata agentbridge reads to learn which did a sealed message is for.
DST_DID_FIELD = "a2a-dst-did"


class AgentBridge(DidKey, SlimIdentity):
    """``did-key`` plus the agentbridge conventions: an envelope on every message, an optional human binding.

    ``require_seal`` (default: on when ``seal_to`` is set) refuses a message that is not a sealed
    envelope. Without it a plain bearer token is accepted too, and a bearer is not bound to the message body.
    """

    scheme: ClassVar[str] = "agentbridge"
    RETURNS_PAYLOAD: ClassVar[bool] = True
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        **DidKey.PARAMS_SCHEMA,
        "properties": {
            **DidKey.PARAMS_SCHEMA["properties"],
            "binding": {"x-secret": True},
            "human_key": {"x-secret": True},
            "human_key_passphrase": {"x-secret": True},
            "seal_to": {"type": "string", "minLength": 1, "maxLength": 128},
            "require_seal": {"type": "boolean"},
        },
    }

    def __init__(
        self,
        key: Any,
        audience: str,
        ttl: float,
        binding: Any = None,
        human_key: Any = None,
        passphrase: Any = None,
        seal_to: str = "",
        require_seal: bool | None = None,
    ) -> None:
        super().__init__(key, audience, ttl)
        self._binding_ref, self._human_ref, self._passphrase_ref = binding, human_key, passphrase
        self._seal_to = seal_to
        self._require_seal = bool(seal_to) if require_seal is None else require_seal
        self._seen = SeenNonces()

    @classmethod
    def _own_args(cls, params: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "binding": params.get("binding"),
            "human_key": params.get("human_key"),
            "passphrase": params.get("human_key_passphrase"),
            "seal_to": str(params.get("seal_to", "")),
            "require_seal": params.get("require_seal"),
        }

    def __repr__(self) -> str:
        return "AgentBridge()"

    async def present(self, req: PresentRequest) -> Evidence:
        if self._seal_to and req.get("phase") != "sign":
            text = req.get("request", {}).get("body_text")
            if not isinstance(text, str):  # never fall back to the bearer: it is not bound to the message
                raise IdentityError("unsatisfiable", "no_body")
            sealed = self.seal(text.encode(), self._seal_to, float(req["now"]))
            return Evidence(
                payload=sealed.decode(),
                meta={MESSAGE_METADATA_META: {DST_DID_FIELD: self._seal_to}},
                valid_until=float(req["now"]) + self._ttl,
                reusable=False,
            )
        return await super().present(req)

    async def verify(self, inbound: Inbound) -> Verified:
        text = inbound.get("payload")
        if isinstance(text, str) and len(text) <= PROOF_MAX and looks_like_proof(text.encode()):
            now = inbound_now(inbound)
            try:
                did, body, human, jti = read_seal(text.encode(), did_of(self._private()), now, self._seen)
            except ValueError:
                raise IdentityError("refused", "bad_seal") from None

            def commit() -> None:  # the host calls it once the policy accepted the sender: a refused key stores nothing
                try:
                    self._seen.spend(did, jti, now)
                except ValueError:
                    raise IdentityError("refused", "bad_seal") from None

            # a verified binding names a human; whether that human is trusted is for a policy (``humans``)
            claims = {"did": did, "human": human} if human else {"did": did}
            return Verified(
                subject=did, claims=claims, source="signature", payload=body.decode(errors="replace"), commit=commit
            )
        if self._require_seal:
            raise IdentityError("refused", "seal_required")
        return await super().verify(inbound)

    def _binding(self, key: Ed25519PrivateKey, now: float) -> bytes:
        """The binding to send: the ``binding`` certificate (checked), else a fresh one signed by ``human_key``,
        else none."""
        resolver = current_resolver()
        try:
            if self._binding_ref is not None:
                cert = resolver.reveal(self._binding_ref).strip().encode()
                if split_binding(cert + b"\n")[1] or verify_binding(cert, now).agent != did_of(key):
                    raise ValueError("binding is for another agent")
                return cert
            if self._human_ref is not None:
                passphrase = resolver.reveal(self._passphrase_ref) if self._passphrase_ref is not None else ""
                human = load_human_key(resolver.reveal(self._human_ref), passphrase)
                return issue_binding(human, did_of(key), BINDING_NAME, int(now) + BINDING_TTL)
        except ValueError:
            raise IdentityError("invalid", "binding") from None
        return b""

    def seal(self, body: bytes, audience: str, now: float) -> bytes:
        """The text a peer that asks for a DID proof takes as a message: ``body`` signed with this key, with a
        human binding in front when the scheme has one."""
        key = self._private()
        return seal(key, audience, body, now, binding=self._binding(key, now))

    def open_seal(self, data: bytes, now: float) -> tuple[str, bytes, str]:
        """``(sender did, body, human did)`` of a sealed message, refused when forged, stale, addressed to another
        agent or seen before. The human is empty when the message has no binding; a binding says that the holder of
        that human key vouches for the sender, and a policy decides whether that human is trusted."""
        key = self._private()
        return open_seal(data, did_of(key), now, self._seen)

    def slim_identity(self, admit: Callable[[str], bool] | None = None) -> tuple[Any, Any]:
        """A fresh ``(IdentityProvider, IdentityVerifier)`` of slim-bindings for one SLIM app: it proves this key's
        did to its peers and admits the dids ``admit`` accepts, and itself (MLS verifies the app's own token too).
        Without ``admit`` there is nobody to admit and the scheme refuses (``refused:no_policy``)."""
        if admit is None:
            raise IdentityError("refused", "no_policy")
        key = self._private()
        own = did_of(key)
        from library_ioa.plugins.identity.agentbridge_slim import DidProvider, DidVerifier

        return DidProvider(key), DidVerifier(lambda did: did == own or admit(did))
