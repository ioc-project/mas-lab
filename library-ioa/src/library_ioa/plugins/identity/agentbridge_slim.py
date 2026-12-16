#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``agentbridge`` scheme as a SLIM app identity: a self-issued DID-JWT bound to the app's session signing key.

The token is the one the AGNTCY agentbridge reads: header ``{alg: EdDSA, typ: JWT, kid: did}``, claims ``iss`` =
``sub`` = the agent's ``did:key``, ``aud`` = the string ``polis-slim-did-jwt/v1``, ``iat`` = ``nbf``, ``exp`` = ``iat``
+ 300 s, and ``pubkey`` = base64 of the app's session signature public key. The verifier admits the dids the
check it is given accepts.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable

import slim_bindings as sb
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mas.library.standard.lib.identity.contract import IdentityError

from library_ioa.plugins.identity.did_key import check_did_jwt, did_of, sign_did_jwt

AUDIENCE = "polis-slim-did-jwt/v1"  # the audience of an agentbridge SLIM app token: a token for that channel only
TTL = 300
MAX_LIFETIME = TTL + 30  # the verifier bounds exp - iat by the ttl and the clock skew


class DidProvider(sb.IdentityProvider):
    """Mints the app's token. One object per app: SLIM installs the app's session signing keys into it."""

    def __init__(self, key: Ed25519PrivateKey) -> None:
        self._key = key
        self._did = did_of(key)
        self._keys = sb.generate_signature_keys()
        self._installed = False
        self._token = ("", 0.0)  # (token, renew after)
        self._lock = threading.Lock()  # SLIM calls the provider from its own threads

    async def initialize(self) -> None:
        pass

    def get_id(self) -> str:
        return self._did

    def get_token(self) -> str:
        now = time.time()
        with self._lock:
            token, renew_after = self._token
            if now >= renew_after:
                claims = {"aud": AUDIENCE, "pubkey": base64.b64encode(self._keys.public_key).decode()}
                token = sign_did_jwt(self._key, now, TTL, extra=claims)[0]
                self._token = (token, now + TTL / 2)
            return token

    def get_signature_keys(self) -> sb.SignatureKeys:
        with self._lock:
            return self._keys

    def mls_signature_keys_installed(self) -> bool:
        with self._lock:
            return self._installed

    def set_signature_keys(self, private_key: bytes, public_key: bytes) -> None:
        with self._lock:
            self._keys = sb.SignatureKeys(secret_key=private_key, public_key=public_key)
            self._installed = True
            self._token = ("", 0.0)  # the next token carries the new public key

    def export_identity(self) -> None:
        return None  # no persistence

    def holds_long_term_signing_key(self) -> bool:
        return False

    def restore_identity(self, identity: sb.IdentityExport) -> None:
        raise sb.IdentityCallbackError.Failed("no persistence")


class DidVerifier(sb.IdentityVerifier):
    """Admits the tokens of the dids ``admit`` accepts and recovers the peer's session signing key from ``pubkey``."""

    def __init__(self, admit: Callable[[str], bool]) -> None:
        self._admit = admit

    async def initialize(self) -> None:
        pass

    def _check(self, token: str) -> tuple[str, bytes, dict]:
        try:
            did, claims = check_did_jwt(token, time.time(), AUDIENCE, MAX_LIFETIME)
            if not self._admit(did):
                raise IdentityError("refused", "not_admitted")
            pubkey = base64.b64decode(claims["pubkey"], validate=True)
        except IdentityError as exc:
            raise sb.IdentityCallbackError.Failed(f"DID-JWT rejected: {exc.reason or exc.code}") from None
        except (KeyError, TypeError, ValueError):
            raise sb.IdentityCallbackError.Failed("DID-JWT rejected: bad pubkey") from None
        if not pubkey:
            raise sb.IdentityCallbackError.Failed("DID-JWT rejected: empty pubkey")
        return did, pubkey, dict(claims)

    async def verify_async(self, token: str) -> None:
        self._check(token)

    def verify(self, token: str) -> None:
        self._check(token)

    def get_claims(self, token: str) -> str:
        return json.dumps(self._check(token)[2])

    def get_subject(self, token: str) -> str:
        return self._check(token)[0]

    def get_public_key(self, token: str) -> bytes:
        return self._check(token)[1]

    def verify_key_binding(self, token: str, public_key: bytes) -> None:
        if self._check(token)[1] != public_key:
            raise sb.IdentityCallbackError.PublicKeyMismatch("token bound to another key")
