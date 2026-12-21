#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An in-process signer and verifier for tests and examples of carried state.

They use a shared secret (HMAC-SHA256 from the standard library), so they prove the contract's checks (signature,
identity, replay, expiry) in one process. They are not what two organisations use: a real signer (EdDSA, keys
published in an Agent Card) is an adaptation layer behind the same two interfaces, and the contract never imports it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


def _tag(key: bytes, payload: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(key, payload, hashlib.sha256).digest()).decode().rstrip("=")


class HmacSigner:
    """Signs for one key. ``alg`` is ``HS256``: a test algorithm, never offered to a peer outside the process."""

    alg = "HS256"

    def __init__(self, kid: str, key: bytes) -> None:
        self.kid, self._key = kid, key

    def sign(self, payload: bytes) -> str:
        return _tag(self._key, payload)


class HmacVerifier:
    """Knows which identity owns each key id: ``verify`` returns that identity when the signature is valid."""

    def __init__(self, keys: dict[str, tuple[str, bytes]]) -> None:
        self._keys = dict(keys)

    def verify(self, kid: str, alg: str, payload: bytes, signature: str) -> str | None:
        owner = self._keys.get(kid)
        if owner is None or alg != HmacSigner.alg:
            return None
        identity, key = owner
        return identity if hmac.compare_digest(_tag(key, payload), signature) else None


class HmacKeyStore:
    """An in-process key store: key references mapped to the ``(kid, key)`` of the signer they name."""

    def __init__(self, keys: dict[str, tuple[str, bytes]]) -> None:
        self._keys = dict(keys)

    def signer(self, ref: str) -> HmacSigner | None:
        held = self._keys.get(ref)
        return HmacSigner(*held) if held else None
