#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The did-key SLIM identity token: the claims agentbridge reads, and what the verifier refuses."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sb = pytest.importorskip("slim_bindings")
if not hasattr(sb, "IdentityProvider"):
    pytest.skip(
        "the did-key SLIM identity needs slim-bindings 3.5 or later (custom identity provider)", allow_module_level=True
    )

from library_ioa.plugins.identity.agentbridge_slim import AUDIENCE, DidProvider, DidVerifier  # noqa: E402
from library_ioa.plugins.identity.did_key import did_of, sign_did_jwt  # noqa: E402

KEY, STRANGER = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
DID = did_of(KEY)
PUBKEY = base64.b64encode(b"\x04" + bytes(64)).decode()


def _part(token: str, index: int) -> dict[str, Any]:
    text = token.split(".")[index]
    return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))


def _token(key: Ed25519PrivateKey = STRANGER, *, age: float = 0, ttl: float = 300, **claims: Any) -> str:
    base: dict[str, Any] = {"aud": AUDIENCE, "pubkey": PUBKEY}
    base.update(claims)
    return sign_did_jwt(key, time.time() - age, ttl, extra={k: v for k, v in base.items() if v is not None})[0]


def test_the_minted_token_is_the_one_agentbridge_reads() -> None:
    provider = DidProvider(KEY)
    token = provider.get_token()
    assert provider.get_id() == DID
    assert _part(token, 0) == {"alg": "EdDSA", "typ": "JWT", "kid": DID}
    claims = _part(token, 1)
    assert set(claims) == {"iss", "sub", "aud", "iat", "nbf", "exp", "pubkey"}
    assert claims["iss"] == claims["sub"] == DID
    assert claims["aud"] == "polis-slim-did-jwt/v1"
    assert claims["iat"] == claims["nbf"] and claims["exp"] - claims["iat"] == 300
    assert claims["pubkey"] == base64.b64encode(provider.get_signature_keys().public_key).decode()
    assert provider.get_token() == token  # cached until half its life is gone


def test_installed_session_keys_go_into_the_next_token() -> None:
    provider = DidProvider(KEY)
    assert provider.mls_signature_keys_installed() is False
    provider.set_signature_keys(b"s" * 32, b"p" * 65)
    assert provider.mls_signature_keys_installed() is True
    assert _part(provider.get_token(), 1)["pubkey"] == base64.b64encode(b"p" * 65).decode()


def test_an_admitted_token_is_accepted_and_binds_its_session_key() -> None:
    provider = DidProvider(KEY)
    verifier = DidVerifier({DID}.__contains__)
    token = provider.get_token()
    verifier.verify(token)
    assert verifier.get_subject(token) == DID
    assert verifier.get_public_key(token) == provider.get_signature_keys().public_key
    assert json.loads(verifier.get_claims(token))["sub"] == DID
    verifier.verify_key_binding(token, provider.get_signature_keys().public_key)
    with pytest.raises(sb.IdentityCallbackError.PublicKeyMismatch):
        verifier.verify_key_binding(token, b"other")


def _refusals() -> dict[str, str]:
    forged_kid = _token(STRANGER).split(".")
    head = base64.urlsafe_b64encode(json.dumps({"alg": "EdDSA", "kid": DID}).encode()).rstrip(b"=").decode()
    return {
        "list aud": _token(KEY, aud=[AUDIENCE]),
        "missing aud": _token(KEY, aud=None),
        "wrong aud": _token(KEY, aud="someone-else"),
        "expired": _token(KEY, age=1000),
        "over-long ttl": _token(KEY, ttl=1000),
        "missing pubkey": _token(KEY, pubkey=None),
        "empty pubkey": _token(KEY, pubkey=""),
        "not admitted": _token(STRANGER),
        "admitted kid, other key": f"{head}.{forged_kid[1]}.{forged_kid[2]}",
        "not a jwt": "nonsense",
    }


@pytest.mark.parametrize("case", list(_refusals()))
def test_the_verifier_refuses(case: str) -> None:
    verifier = DidVerifier({DID}.__contains__)
    with pytest.raises(sb.IdentityCallbackError.Failed):
        verifier.verify(_refusals()[case])


def test_the_verifier_asks_the_check_it_is_given_and_never_a_list_of_its_own() -> None:
    """The set of who may connect is the policy's: change what the check says and the same token goes or stays."""
    allowed = {DID}
    verifier = DidVerifier(allowed.__contains__)
    token = _token(KEY)
    verifier.verify(token)
    allowed.clear()
    with pytest.raises(sb.IdentityCallbackError.Failed, match="not_admitted"):
        verifier.verify(token)
