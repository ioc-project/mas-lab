#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The did-key scheme: the conformance kit, the did:key encoding, and the refusals that matter."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from library_ioa.plugins.identity.did_key import (
    DID_PREFIX,
    MAX_TOKEN,
    MULTICODEC_ED25519,
    DidKey,
    _b58encode,
    b64,
    did_of,
    public_key_of,
    unb64,
)
from mas.library.standard.lib.identity.contract import IdentityError, IdentityScheme, Inbound
from mas.runtime.secrets.ref import SecretRef
from mas.testkit.contracts.identity import SchemeConformance
from mas.testkit.mocks.identity import MOCK_NOW, bound_secrets, make_request

AUD = "acme/lab/room"


def _pem(key: Ed25519PrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


ME, OTHER, STRANGER = (Ed25519PrivateKey.generate() for _ in range(3))
PARAMS: dict[str, Any] = {"key": SecretRef(name="me"), "audience": AUD}


def _scheme(key: Ed25519PrivateKey = ME, **extra: Any) -> DidKey:
    return DidKey.from_spec({**PARAMS, "key": SecretRef(name="k"), **extra})


def _show(key: Ed25519PrivateKey, **extra: Any) -> Inbound:
    with bound_secrets({"k": _pem(key)}):
        evidence = asyncio.run(_scheme(key, **extra).present(make_request()))
    return Inbound(
        direction="request", headers=evidence["headers"], now=MOCK_NOW, audience={"protocol": "x", "target": AUD}
    )


def _verify(inbound: Inbound, **extra: Any) -> Any:
    return asyncio.run(_scheme(**extra).verify(inbound))


# The kit checks a verifier an hour before the expiry of a credential, and a token is not accepted before its
# ``iat``: the credentials of the kit live an hour.
HOUR: dict[str, Any] = {**PARAMS, "ttl": 3600}


class TestDidKeyConformance(SchemeConformance):
    canary = _pem(ME)  # the key itself: the kit looks for it in every output

    def make_scheme(self) -> IdentityScheme:
        return DidKey.from_spec(self.good_params())

    def good_params(self) -> dict[str, Any]:
        return dict(HOUR)

    def secrets(self) -> dict[str, str]:
        return {"me": self.canary}

    def valid_inbound(self, scheme: IdentityScheme, audience: str | None = None) -> Inbound:
        holder = DidKey.from_spec({**HOUR, "audience": audience or AUD})
        evidence = asyncio.run(holder.present(make_request()))
        return Inbound(
            direction="request", headers=evidence["headers"], audience={"protocol": "x", "target": audience or AUD}
        )

    def message_inbound(self, scheme: IdentityScheme) -> Inbound:
        with bound_secrets({"o": _pem(OTHER)}):
            sender = DidKey.from_spec({**HOUR, "key": SecretRef(name="o")})
            text = sender.seal(b"hello", did_of(ME), MOCK_NOW).decode()
        return Inbound(direction="request", payload=text, audience={"protocol": "a2a", "target": AUD})

    def expiry_probe(self, scheme: IdentityScheme) -> tuple[Inbound, float]:
        return self.valid_inbound(scheme), MOCK_NOW + 3600


def test_the_did_key_is_the_multibase_multicodec_form_of_the_public_key() -> None:
    # RFC 8032 test vector 1 and its published did:key
    key = Ed25519PrivateKey.from_private_bytes(
        bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    )
    did = did_of(key)
    assert did == "did:key:z6MktwupdmLXVVqTzCw4i46r4uGyosGXRnR3XjN4Zq7oMMsw"
    assert public_key_of(did).public_bytes_raw() == key.public_key().public_bytes_raw()
    with pytest.raises(ValueError):
        public_key_of("did:key:z6Mk0")  # '0' is not base58


def test_the_token_has_the_claims_of_a_did_jwt() -> None:
    token = _show(ME)["headers"]["authorization"].split()[1]
    head, body = (json.loads(base64.urlsafe_b64decode(p + "==")) for p in token.split(".")[:2])
    assert head == {"alg": "EdDSA", "typ": "JWT", "kid": did_of(ME)}
    assert body == {
        "iss": did_of(ME), "sub": did_of(ME), "aud": AUD, "iat": 1_000_000, "nbf": 1_000_000, "exp": 1_000_300,
    }  # fmt: skip


def test_any_valid_key_verifies_and_is_named_by_its_did() -> None:
    """The scheme proves who signed and nothing else: which did may call is for an authorization policy."""
    for key in (OTHER, STRANGER):
        verified = _verify(_show(key))
        assert verified["subject"] == did_of(key) and verified["claims"] == {"did": did_of(key)}


def test_the_scheme_says_it_admits_any_holder_so_the_host_asks_for_a_policy() -> None:
    assert DidKey.ADMITS_ANY_HOLDER is True


def test_a_did_signed_by_another_key_is_refused() -> None:
    forged = _show(STRANGER)["headers"]["authorization"].split()[1].split(".")
    head = base64.urlsafe_b64encode(json.dumps({"alg": "EdDSA", "kid": did_of(ME)}).encode()).rstrip(b"=").decode()
    with pytest.raises(IdentityError):
        _verify(
            Inbound(
                direction="request", headers={"authorization": f"Bearer {head}.{forged[1]}.{forged[2]}"}, now=MOCK_NOW
            )
        )


def test_a_token_for_another_audience_or_past_its_expiry_is_refused() -> None:
    elsewhere = _show(ME, audience="acme/lab/other")
    with pytest.raises(IdentityError) as refused:
        _verify(elsewhere)
    assert refused.value.reason == "wrong_audience"
    late = {**_show(ME), "now": MOCK_NOW + 400}
    with pytest.raises(IdentityError) as expired:
        _verify(Inbound(**late))
    assert expired.value.code == "expired"


def test_the_members_param_is_gone_and_is_refused_not_ignored() -> None:
    """A spec that still lists members must not run as if it did: nobody is admitted by a list the scheme drops."""
    with pytest.raises(IdentityError) as refused:
        DidKey.from_spec({**PARAMS, "members": [did_of(ME)]})
    assert str(refused.value) == "invalid:params"


# A message sealed and signed by the AGNTCY agentbridge (`seal_and_sign`) with the key of bytes 0..31.
RUST_KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
RUST_ENVELOPE = (
    b"POLIS-DID-PROOF/1\n"
    b"did:key:z6MkehRgf7yJbgaGfYsdoAsKdBPE3dj2CYhowQdcjqSJgvVd\n"
    b"9IaisuUoI5SF8eklnzG1VSajOQRcsx8E7tgEgg2VOUneT7AJj96ts4NR94VowD99f5hV1o3-Qyb_BfA7neEhCA\n"
    b'{"jti":"9504821e-bfb9-46a7-97c6-43d2884f4a0d","iat":1797327370,"aud":"did:key:z6MkhFwXNFWosLeugvSf4wcL9t3uuRXueGSFTRgSvHhWj5G2","body":"dGFzazogaGVsbG8="}'
)
RUST_AT = 1797327370.0
RECEIVER = Ed25519PrivateKey.from_private_bytes(bytes(range(32, 64)))


def test_the_key_is_also_a_base64_seed() -> None:
    seed = ME.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    with bound_secrets({"k": base64.b64encode(seed).decode()}):
        assert _scheme().identities()[0]["subject"] == did_of(ME)
    for bad in (base64.b64encode(seed[:16]).decode(), "not base64 !"):
        with bound_secrets({"k": bad}), pytest.raises(IdentityError):
            _scheme().identities()


# --- what a verifier refuses ---------------------------------------------------------------------------------------


def _craft(claims: dict[str, Any] | None = None, header: dict[str, Any] | None = None, key: Ed25519PrivateKey = ME, *,
           signer: Ed25519PrivateKey | None = None) -> Inbound:  # fmt: skip
    """A token signed by ``signer`` (default ``key``) with the claims and header of a good one, changed by the
    arguments (a ``None`` value removes the field). The JSON is written with ``NaN`` and ``Infinity`` allowed."""
    now = int(MOCK_NOW)
    head: dict[str, Any] = {"alg": "EdDSA", "typ": "JWT", "kid": did_of(key), **(header or {})}
    body: dict[str, Any] = {
        "iss": did_of(key), "sub": did_of(key), "aud": AUD, "iat": now, "nbf": now, "exp": now + 300, **(claims or {}),
    }  # fmt: skip
    text = ".".join(b64(json.dumps({k: v for k, v in p.items() if v is not None}).encode()) for p in (head, body))
    token = f"{text}.{b64((signer or key).sign(text.encode()))}"
    return Inbound(
        direction="request",
        headers={"authorization": f"Bearer {token}"},
        now=MOCK_NOW,
        audience={"protocol": "x", "target": AUD},
    )


def test_the_crafted_token_is_accepted_so_the_refusals_below_are_the_changes() -> None:
    assert _verify(_craft())["subject"] == did_of(ME)


B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
NOW = int(MOCK_NOW)
REFUSED: dict[str, dict[str, Any]] = {
    "alg none": {"header": {"alg": "none"}},
    "alg not EdDSA": {"header": {"alg": "HS256"}},
    "kid is a list": {"header": {"kid": [did_of(ME)]}},
    "iss is not the kid": {"claims": {"iss": did_of(OTHER)}},
    "sub is not the kid": {"claims": {"sub": did_of(OTHER)}},
    "no aud": {"claims": {"aud": None}},
    "aud is a list": {"claims": {"aud": [AUD]}},
    "no iat": {"claims": {"iat": None}},
    "no exp": {"claims": {"exp": None}},
    "iat in the future": {"claims": {"iat": NOW + 1000, "nbf": NOW, "exp": NOW + 1300}},
    "nbf in the future": {"claims": {"nbf": NOW + 1000}},
    "exp is NaN": {"claims": {"exp": float("nan")}},
    "exp is Infinity": {"claims": {"exp": float("inf")}},
    "iat is -Infinity": {"claims": {"iat": float("-inf")}},
    "exp is a bool": {"claims": {"exp": True}},
    "exp is a string": {"claims": {"exp": str(NOW + 300)}},
    "exp far away": {"claims": {"exp": 10**12}},
    "exp beyond a float": {"claims": {"exp": 10**400}},
    "lives longer than the ttl": {"claims": {"exp": NOW + 400}},
    "exp before iat": {"claims": {"exp": NOW - 5}},
    "signed by another key": {"signer": STRANGER},
}


@pytest.mark.parametrize("case", list(REFUSED))
def test_a_verifier_refuses(case: str) -> None:
    with pytest.raises(IdentityError):
        _verify(_craft(**REFUSED[case]))


def test_a_token_is_refused_for_its_size_whatever_it_says() -> None:
    big = _craft({"pad": "x" * MAX_TOKEN})
    assert len(big["headers"]["authorization"]) > MAX_TOKEN
    with pytest.raises(IdentityError) as refused:
        _verify(big)
    assert refused.value.reason == "bad_token"


def test_a_signature_in_a_non_canonical_base64url_text_is_refused() -> None:
    inbound = _craft()
    signed, _, sig = inbound["headers"]["authorization"].split()[1].rpartition(".")
    last = sig[-1]  # a 64-byte signature takes 86 characters: the last one holds 4 spare bits
    pad = sig[:-1]
    other = next(c for c in B64 if c != last and base64.urlsafe_b64decode(pad + c + "==") == unb64(sig))
    assert _verify(inbound)  # the canonical text is the token of the others
    with pytest.raises(IdentityError):
        _verify({**inbound, "headers": {"authorization": f"Bearer {signed}.{pad}{other}"}})  # type: ignore[arg-type]


def test_a_verifier_without_a_clock_refuses() -> None:
    inbound = dict(_craft())
    del inbound["now"]
    with pytest.raises(IdentityError) as refused:
        _verify(Inbound(**inbound))
    assert refused.value.reason == "no_clock"


def test_a_slim_app_token_is_no_bearer() -> None:
    slim = "polis-slim-did-jwt/v1"
    with pytest.raises(IdentityError) as elsewhere:  # for the audience of a call it is the wrong audience
        _verify(_craft({"aud": slim, "pubkey": "AAAA"}))
    assert elsewhere.value.reason == "wrong_audience"
    assert _verify(_craft({"aud": slim}), audience=slim)["subject"] == did_of(ME)  # the audience alone is no fault
    with pytest.raises(IdentityError):  # a token bound to a session key is for that channel, even where aud matches
        _verify(_craft({"aud": slim, "pubkey": "AAAA"}), audience=slim)


def test_the_audience_is_never_empty() -> None:
    no_audience = {"key": SecretRef(name="k")}
    with bound_secrets({"k": _pem(ME)}):
        holder = DidKey.from_spec(no_audience)
        with pytest.raises(IdentityError) as unsatisfiable:
            asyncio.run(holder.present(make_request(target="")))
        assert unsatisfiable.value.reason == "no_audience"
    inbound = {**_craft(), "audience": {"protocol": "x", "target": ""}}
    with pytest.raises(IdentityError) as refused:
        asyncio.run(DidKey.from_spec(no_audience).verify(Inbound(**inbound)))  # type: ignore[typeddict-item]
    assert refused.value.reason == "no_audience"


def _did_of_bytes(raw: bytes) -> str:
    return DID_PREFIX + _b58encode(MULTICODEC_ED25519 + raw)


# The points of order 1, 2 and 4 (twice): a did:key of one verifies a signature nobody made.
SMALL_ORDER = [
    bytes([1]) + bytes(31),
    bytes([0xEC]) + bytes([0xFF] * 30) + bytes([0x7F]),
    bytes(32),
    bytes(31) + bytes([0x80]),
]


@pytest.mark.parametrize("raw", SMALL_ORDER)
def test_a_token_of_a_small_order_did_is_refused_whatever_its_signature(raw: bytes) -> None:
    """The member list used to keep these dids out; now the verifier refuses them itself."""
    with pytest.raises(ValueError):
        public_key_of(_did_of_bytes(raw))
    did = _did_of_bytes(raw)
    now = int(MOCK_NOW)
    claims = {"iss": did, "sub": did, "aud": AUD, "iat": now, "nbf": now, "exp": now + 300}
    text = ".".join(b64(json.dumps(p).encode()) for p in ({"alg": "EdDSA", "typ": "JWT", "kid": did}, claims))
    for signature in (bytes([1]) + bytes(63), bytes(64)):  # the signatures a small-order key "verifies" for any text
        token = f"{text}.{b64(signature)}"
        inbound = Inbound(
            direction="request",
            headers={"authorization": f"Bearer {token}"},
            now=MOCK_NOW,
            audience={"protocol": "x", "target": AUD},
        )
        with pytest.raises(IdentityError):
            _verify(inbound)


def test_a_key_that_is_an_encrypted_pem_is_an_invalid_key_not_a_crash() -> None:
    encrypted = ME.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(b"pw")
    ).decode()
    with bound_secrets({"k": encrypted}), pytest.raises(IdentityError) as refused:
        _scheme().identities()
    assert str(refused.value) == "invalid:key"
