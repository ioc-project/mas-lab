#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``did-key`` scheme: an agent is its own Ed25519 key, shown as a ``did:key`` and a signed DID-JWT.

The holder signs a short-lived JWT (``alg`` EdDSA, ``iss`` = ``sub`` = its ``did:key``, ``aud``). The
verifier trusts only the ``did:key`` members it is given: a token from any other key has no entry and is refused.
Nothing here is specific to one stack; the AGNTCY agentbridge conventions are in ``agentbridge.py``.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, ClassVar, Self

from mas._dist import extra_hint

try:
    import jwt
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
except ImportError as exc:
    raise ImportError(
        "The did-key identity scheme requires extra 'did-key' (cryptography>=42, PyJWT>=2.8, slim-bindings>=3.5). "
        f"Install with: {extra_hint('did-key', file=__file__)}"
    ) from exc
from mas.library.standard.lib.identity.contract import (
    CAP_DESCRIBE,
    CAP_VERIFY,
    Describer,
    Evidence,
    IdentityError,
    IdentityInfo,
    IdentityScheme,
    Inbound,
    PresentRequest,
    PublicView,
    Verified,
    Verifier,
)
from mas.library.standard.lib.identity.rules import validate
from mas.runtime.secrets import current_resolver

IDENTITY = "key"
DID_PREFIX = "did:key:z"
MULTICODEC_ED25519 = b"\xed\x01"
DEFAULT_TTL = 300.0
LEEWAY = 30
MAX_TOKEN = 2048
_P = 2**255 - 19  # the field of Curve25519
_D = -121665 * pow(121666, -1, _P) % _P  # the Edwards constant of Ed25519
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(raw: bytes) -> str:
    number = int.from_bytes(raw, "big")
    out = ""
    while number:
        number, rest = divmod(number, 58)
        out = _B58[rest] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def _b58decode(text: str) -> bytes:
    number = 0
    for char in text:
        number = number * 58 + _B58.index(char)  # ValueError on a character outside the alphabet
    body = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return b"\0" * (len(text) - len(text.lstrip("1"))) + body


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64(raw) != text:  # the last character may hold spare bits: only the canonical text is one token
        raise ValueError("not canonical base64url")
    return raw


def did_of(key: Ed25519PrivateKey | Ed25519PublicKey) -> str:
    """The ``did:key`` of an Ed25519 key: ``z`` + base58btc of the multicodec 0xed01 and the 32 public bytes."""
    public = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return DID_PREFIX + _b58encode(MULTICODEC_ED25519 + raw)


def _small_order(raw: bytes) -> bool:
    """True when the 32 bytes are not a curve point, or a point of order 8 or less (twisted Edwards, a = -1)."""
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    ratio = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P  # x**2
    x = pow(ratio, (_P + 3) // 8, _P)
    if x * x % _P != ratio:
        x = x * pow(2, (_P - 1) // 4, _P) % _P  # times a square root of -1
        if x * x % _P != ratio:
            return True
    for _ in range(3):  # [8]A is the identity (0, 1) only for a point of small order
        k = _D * x * x % _P * y * y % _P
        x, y = 2 * x * y * pow(1 + k, -1, _P) % _P, (y * y + x * x) * pow(1 - k, -1, _P) % _P
    return (x, y) == (0, 1)


def public_key_of(did: str) -> Ed25519PublicKey:
    """The public key a ``did:key`` names. ``ValueError`` for anything that is not an Ed25519 ``did:key``, and
    for a point of small order: such a key verifies a signature nobody made."""
    if not isinstance(did, str) or not did.startswith(DID_PREFIX):
        raise ValueError("not a did:key")
    raw = _b58decode(did[len(DID_PREFIX) :])
    if len(raw) != 34 or not raw.startswith(MULTICODEC_ED25519) or _small_order(raw[2:]):
        raise ValueError("not an Ed25519 did:key")
    return Ed25519PublicKey.from_public_bytes(raw[2:])


def load_private_key(text: str) -> Ed25519PrivateKey:
    """The Ed25519 key of a PKCS#8 PEM, or of a base64 32-byte seed. ``ValueError`` when it is anything else."""
    pem = str(text)
    if "-----" not in pem:
        try:
            seed = base64.b64decode(pem.strip(), validate=True)
        except ValueError:
            raise ValueError("not an Ed25519 key") from None
        if len(seed) != 32:
            raise ValueError("not an Ed25519 key")
        return Ed25519PrivateKey.from_private_bytes(seed)
    key = serialization.load_pem_private_key(str(pem).encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("not an Ed25519 key")
    return key


def sign_did_jwt(
    key: Ed25519PrivateKey, now: float, ttl: float, audience: str = "", extra: Mapping[str, Any] | None = None
) -> tuple[str, int]:
    """``(token, exp)``: a DID-JWT for ``key`` valid from ``now`` for ``ttl`` seconds, with ``extra`` claims.
    Deterministic."""
    did = did_of(key)
    iat = int(now)
    exp = iat + int(ttl)
    claims: dict[str, Any] = {"iss": did, "sub": did, "iat": iat, "nbf": iat, "exp": exp}
    if audience:
        claims["aud"] = audience
    claims.update(extra or {})
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": did}), exp


def _number(value: Any) -> float:
    """A claim that is a number of the clock: ``NaN`` and ``Infinity`` (which json accepts) compare false forever."""
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("not a finite number")
    return value


def check_did_jwt(
    token: str, members: Collection[str], now: float, audience: str, max_lifetime: float
) -> tuple[str, Mapping[str, Any]]:
    """``(did, claims)`` of ``token``, or ``IdentityError``. Only a member is accepted, and only for ``audience``
    (the token's ``aud`` must be that string). The token needs ``iat`` and ``exp``; ``exp - iat`` is at most
    ``max_lifetime`` seconds, and neither ``iat`` nor ``nbf`` is in the future (beyond ``LEEWAY``)."""
    refused = IdentityError("refused", "bad_token")
    if not audience:
        raise IdentityError("refused", "no_audience")
    if len(token) > MAX_TOKEN:
        raise refused
    try:
        head, _, proof = token.split(".")
        header = jwt.get_unverified_header(token)
        did = header["kid"]
        if header["alg"] != "EdDSA" or did not in members:
            raise refused
        for part in (head, proof):
            unb64(part)  # only the canonical text is one token (PyJWT accepts spare bits)
        # PyJWT checks the signature only: time, audience and issuer are checked below on the injected clock.
        claims = jwt.decode(
            token,
            public_key_of(did),
            algorithms=["EdDSA"],
            options={"verify_exp": False, "verify_nbf": False, "verify_iat": False, "verify_aud": False},
        )
        iat, exp = _number(claims["iat"]), _number(claims["exp"])
        nbf = _number(claims.get("nbf", iat))
        if claims["iss"] != did or claims["sub"] != did or not 0 < exp - iat <= max_lifetime:
            raise refused
    except IdentityError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, jwt.PyJWTError):
        raise refused from None
    if now > exp + LEEWAY:
        raise IdentityError("expired")
    if max(iat, nbf) > now + LEEWAY:
        raise refused
    if claims.get("aud") != audience:
        raise IdentityError("refused", "wrong_audience")
    return did, claims


def inbound_now(inbound: Inbound) -> float:
    """The host clock of an inbound call. A verifier that cannot tell the time refuses (a missing clock is not 0)."""
    try:
        return float(inbound["now"])
    except (KeyError, TypeError, ValueError):
        raise IdentityError("refused", "no_clock") from None


class DidKey(IdentityScheme, Verifier, Describer):
    """Holder (``present``) and verifier (``verify``) of a DID-JWT in the ``authorization`` header."""

    scheme: ClassVar[str] = "did-key"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_VERIFY, CAP_DESCRIBE})
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "required": ["key"],
        "additionalProperties": False,
        "properties": {
            "key": {"x-secret": True},
            "members": {"type": "array", "items": {"type": "string", "maxLength": 128}, "maxItems": 256},
            "audience": {"type": "string", "minLength": 1, "maxLength": 256},
            "ttl": {"type": "number", "minimum": 30, "maximum": 86400},
        },
    }

    #: The params that list ``did:key`` values; ``from_spec`` checks each one.
    DID_LISTS: ClassVar[tuple[str, ...]] = ("members",)

    def __init__(self, key: Any, members: Sequence[str], audience: str, ttl: float) -> None:
        self._key_ref = key  # a SecretRef: revealed only where it signs or names the did
        self._members = frozenset(members)
        self._audience = audience
        self._ttl = ttl

    @classmethod
    def _own_args(cls, params: Mapping[str, Any]) -> dict[str, Any]:
        """The constructor arguments a subclass adds to the ones of this scheme."""
        return {}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        if validate(params, cls.PARAMS_SCHEMA):
            raise IdentityError("invalid", "params")
        try:
            for name in cls.DID_LISTS:
                for did in params.get(name, []):
                    public_key_of(did)
        except ValueError:
            raise IdentityError("invalid", "member") from None
        return cls(
            params["key"],
            list(params.get("members", [])),
            str(params.get("audience", "")),
            float(params.get("ttl", DEFAULT_TTL)),
            **cls._own_args(params),
        )

    def __repr__(self) -> str:
        return f"DidKey(members={len(self._members)})"

    def _private(self) -> Ed25519PrivateKey:
        try:
            return load_private_key(current_resolver().reveal(self._key_ref))
        except (ValueError, TypeError, UnsupportedAlgorithm):  # not a key, or an encrypted PEM
            raise IdentityError("invalid", "key") from None

    def _audience_of(self, call: Mapping[str, Any], code: str) -> str:
        """The audience a token is for: the configured one, else the call's target. Never empty."""
        audience = self._audience or str(call.get("audience", {}).get("target", ""))
        if not audience:
            raise IdentityError(code, "no_audience")
        return audience

    def identities(self) -> Sequence[IdentityInfo]:
        return [IdentityInfo(id=IDENTITY, kind="did", subject=did_of(self._private()), labels=[], status="active")]

    def select(self, req: PresentRequest) -> str | None:
        return IDENTITY

    async def present(self, req: PresentRequest) -> Evidence:
        if req.get("phase") == "sign":
            raise IdentityError("unsatisfiable", "no_sign")
        if req.get("identity", IDENTITY) != IDENTITY:
            raise IdentityError("no_credential")
        audience = self._audience_of(req, "unsatisfiable")
        token, exp = sign_did_jwt(self._private(), float(req["now"]), self._ttl, audience)
        return Evidence(headers={"authorization": f"Bearer {token}"}, valid_until=float(exp), reusable=True)

    async def verify(self, inbound: Inbound) -> Verified:
        auth = next((v for k, v in inbound.get("headers", {}).items() if k.lower() == "authorization"), "")
        scheme, _, token = str(auth).partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise IdentityError("refused", "no_token")
        audience = self._audience_of(inbound, "refused")
        did, claims = check_did_jwt(token, self._members, inbound_now(inbound), audience, self._ttl + LEEWAY)
        if "pubkey" in claims:  # a token bound to a session key is for that channel, not a bearer for any call
            raise IdentityError("refused", "bad_token")
        return Verified(subject=did, claims={"did": did}, source="signature", credential_keys=["authorization"])

    async def describe(self, ref: str) -> PublicView:
        if ref != IDENTITY:
            raise IdentityError("no_credential")
        return PublicView(facts={"scheme": self.scheme, "did": did_of(self._private())})
