#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Reference identity schemes that declare the optional features, so their invariants run on a plugin.

``Wallet`` delegates inside its wallet, handshakes, verifies, describes and revokes. ``Exchange`` derives from a
parent outside its wallet. ``Signer`` signs the request it is given. ``Advisory`` is a verifier that answers no
credential with a static hint. Each has a no-argument constructor; ``HOOKS`` gives the kit what it cannot know (the
secret the wallet holds, a delegation, an inbound that verifies). Nothing here reads a clock or draws randomness.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, cast

from mas.library.standard.lib.identity.contract import (
    CAP_DELEGATE,
    CAP_DESCRIBE,
    CAP_HANDSHAKE,
    CAP_REVOKE,
    CAP_SIGN,
    CAP_VERIFY,
    ChallengeRequired,
    Delegation,
    Delegator,
    Describer,
    Evidence,
    Grant,
    HandshakeContext,
    Handshaker,
    IdentityError,
    IdentityInfo,
    IdentityScheme,
    Inbound,
    PresentRequest,
    PublicView,
    Revoker,
    Verified,
    Verifier,
)
from mas.library.standard.lib.identity.rules import check_narrowing, validate
from mas.library.standard.lib.identity.verifier_only import VerifierOnly
from mas.runtime.secrets import SecretRef, current_resolver
from mas.testkit.mocks.identity import MOCK_NOW, MockChannel, make_request

AUD = "https://tools.example"
MAIN = "main"
ACCEPTED = "Bearer an-accepted-token"
MAIN_GRANT: Grant = {"scopes": ["read", "write"], "valid_until": MOCK_NOW + 3600.0, "depth": 0}
TOKEN = SecretRef(name="tok")
PARAMS: Mapping[str, Any] = {
    "type": "object",
    "required": ["token"],
    "additionalProperties": False,
    "properties": {"token": {"x-secret": True}},
}


class Wallet(IdentityScheme, Handshaker, Verifier, Describer, Revoker, Delegator):
    """A wallet of one identity that derives narrower ones inside it, audience-bound and revocable."""

    scheme: ClassVar[str] = "reference_wallet"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {CAP_DELEGATE, CAP_HANDSHAKE, CAP_VERIFY, CAP_DESCRIBE, CAP_REVOKE}
    )
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS

    def __init__(self, token: SecretRef = TOKEN) -> None:
        self._token = token
        self.revoked_ids: set[str] = set()
        self.derived: dict[str, IdentityInfo] = {}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Wallet:
        if validate(params, cls.PARAMS_SCHEMA):
            raise IdentityError("invalid", "params")
        return cls(params["token"])

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    def identities(self) -> Sequence[IdentityInfo]:
        main = IdentityInfo(id=MAIN, kind="agent", subject="", labels=[], status="active", grant=dict(MAIN_GRANT))
        out = [{**main, "status": "revoked" if MAIN in self.revoked_ids else "active"}]
        out += [
            {**info, "status": "revoked" if self._revoked(info["id"]) else "active"} for info in self.derived.values()
        ]
        return cast(list[IdentityInfo], out)

    def select(self, req: PresentRequest) -> str | None:
        return None if MAIN in self.revoked_ids else MAIN

    def own(self, req: PresentRequest) -> Evidence:
        token = current_resolver().reveal(self._token)
        return Evidence(headers={"authorization": "Bearer " + token}, valid_until=req["now"] + 60, reusable=True)

    def _revoked(self, identity: str) -> bool:
        info = self.derived.get(identity)
        return identity in self.revoked_ids or (info is not None and info.get("parent", "") in self.revoked_ids)

    async def present(self, req: PresentRequest) -> Evidence:
        if req.get("phase") == "sign":
            raise IdentityError("unsatisfiable", "no_sign")
        identity = req.get("identity", MAIN)
        info = self.derived.get(identity)
        if identity != MAIN and info is None:
            raise IdentityError("no_credential")
        if self._revoked(identity):
            raise IdentityError("revoked")
        if info is None:
            return self.own(req)
        return {
            "headers": {"authorization": "Bearer obo", "x-on-behalf-of": info["subject"]},
            "valid_until": req["now"] + 60,
            "reusable": True,
            "grant": {**info.get("grant", {}), "audience": req["audience"]["target"]},
        }

    def parent_grant(self, parent: str, delegation: Delegation) -> Mapping[str, Any]:
        return MAIN_GRANT if parent == MAIN else self.derived[parent].get("grant", {})

    async def delegate(self, delegation: Delegation) -> IdentityInfo:
        parent = delegation.get("identity", MAIN)
        if parent != MAIN and parent not in self.derived:
            raise IdentityError("no_credential")
        if self._revoked(parent):
            raise IdentityError("revoked")
        grant = delegation.get("grant", {})
        check_narrowing(
            self.parent_grant(parent, delegation), grant, target=delegation.get("audience", {}).get("target", "")
        )
        digest = hashlib.sha256(repr((parent, sorted(grant.items()))).encode()).hexdigest()[:8]
        info = IdentityInfo(
            id=f"d-{digest}",
            kind="delegated",
            subject=delegation.get("principal", {}).get("subject", ""),
            labels=[],
            status="active",
            grant=dict(grant),
            parent=parent,
        )
        self.derived.setdefault(info["id"], info)
        return self.derived[info["id"]]

    async def handshake(self, ctx: HandshakeContext) -> Evidence:
        if ctx.get("identity", MAIN) != MAIN and ctx["identity"] not in self.derived:
            raise IdentityError("no_credential")
        if MAIN in self.revoked_ids:
            raise IdentityError("revoked")
        return Evidence(meta={"x/session": "s1"})

    async def verify(self, inbound: Inbound) -> Verified:
        if not inbound.get("headers"):
            raise IdentityError("refused", "no_credential")
        if inbound["headers"].get("authorization") != ACCEPTED:
            raise IdentityError("refused", "invalid_token")
        if inbound.get("audience", {}).get("target") != AUD:
            raise IdentityError("refused", "wrong_audience")
        return {"subject": "u", "claims": {}, "source": "token"}

    async def describe(self, ref: str) -> PublicView:
        if ref != MAIN and ref not in self.derived:
            raise IdentityError("no_credential")
        return PublicView(facts={"scheme": "reference_wallet"})

    async def revoke(self, ref: str) -> None:
        if ref != MAIN and ref not in self.derived:
            raise IdentityError("no_credential")
        self.revoked_ids.add(ref)


class Exchange(Wallet):
    """Derives from a parent OUTSIDE its wallet: the derived credential is an exchange of the parent's evidence."""

    scheme: ClassVar[str] = "reference_exchange"

    def parent_grant(self, parent: str, delegation: Delegation) -> Mapping[str, Any]:
        return delegation.get("parent_evidence", {}).get("grant", {})

    async def delegate(self, delegation: Delegation) -> IdentityInfo:
        evidence = delegation.get("parent_evidence")
        if not evidence:
            raise IdentityError("unsatisfiable", "needs_parent_evidence")
        info = await super().delegate({**delegation, "identity": MAIN})
        shown = repr(sorted(evidence.get("headers", {}).items()))
        mark = hashlib.sha256(shown.encode()).hexdigest()[:12]
        out = IdentityInfo(**{**info, "labels": [f"from-{mark}"]})
        self.derived[out["id"]] = out
        return out

    async def present(self, req: PresentRequest) -> Evidence:
        out = await super().present(req)
        info = self.derived.get(req.get("identity", MAIN))
        if info is not None and info.get("labels"):
            out["headers"] = {**out["headers"], "x-exchanged-from": info["labels"][0]}
        return out


class Signer(IdentityScheme):
    """A wallet of one identity that signs the request it is given: the signature is a digest of that request."""

    scheme: ClassVar[str] = "reference_signer"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_SIGN})
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS

    def __init__(self, token: SecretRef = TOKEN) -> None:
        self._token = token

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Signer:
        if validate(params, cls.PARAMS_SCHEMA):
            raise IdentityError("invalid", "params")
        return cls(params["token"])

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    def identities(self) -> Sequence[IdentityInfo]:
        return [IdentityInfo(id=MAIN, kind="agent", subject="", labels=[], status="active", grant=dict(MAIN_GRANT))]

    def select(self, req: PresentRequest) -> str | None:
        return MAIN

    async def present(self, req: PresentRequest) -> Evidence:
        if req.get("phase") == "sign":
            digest = hashlib.sha256(json.dumps(req.get("request", {}), sort_keys=True).encode()).hexdigest()
            return Evidence(headers={"x-signature": digest})
        if req.get("identity", MAIN) != MAIN:
            raise IdentityError("no_credential")
        token = current_resolver().reveal(self._token)
        return Evidence(headers={"authorization": "Bearer " + token}, valid_until=req["now"] + 60, reusable=True)


class Advisory(VerifierOnly):
    """A resource server that answers no credential with a static RFC 6750 hint: realm and scope, no nonce."""

    scheme: ClassVar[str] = "reference_advisory"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_VERIFY})
    ADVISORY_CHALLENGE: ClassVar[bool] = True
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["a"],
        "properties": {"a": {"type": "string"}},
    }

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Advisory:
        if validate(params, cls.PARAMS_SCHEMA):
            raise IdentityError("invalid", "params")
        return cls()

    async def verify(self, inbound: Inbound) -> Verified:
        headers = inbound.get("headers", {})
        if headers.get("authorization") == ACCEPTED:
            if inbound.get("audience", {}).get("target") != AUD:
                raise IdentityError("refused", "wrong_audience")
            return Verified(subject="u", claims={}, source="token")
        if headers.get("authorization"):
            raise IdentityError("refused", "invalid_token")
        raise ChallengeRequired({"realm": "tools", "requirements": ["read"]}, wire='Bearer realm="tools", scope="read"')


def _accepted(target: str) -> Inbound:
    return Inbound(
        direction="request",
        protocol="mcp",
        headers={"authorization": ACCEPTED},
        audience={"protocol": "mcp", "target": target},
    )


def _secrets(self: Any) -> dict[str, str]:
    return {"tok": self.canary}


def _token_params(self: Any) -> dict[str, Any]:
    return {"token": TOKEN}


def _valid_inbound(self: Any, scheme: Any, audience: str | None = None) -> Inbound:
    return _accepted(audience or AUD)


def _evidence_inbound(self: Any, evidence: Any, target: str) -> Inbound:
    return _accepted(target)


def _delegation(self: Any, grant: Grant) -> Delegation:
    return Delegation(
        identity=MAIN,
        grant={"scopes": ["read"], "valid_until": MOCK_NOW + 300.0, "depth": 1},
        principal={"actor": "agent-a", "subject": "user-1"},
        audience={"protocol": "mcp", "target": AUD},
    )


def _exchange_delegation(self: Any, grant: Grant) -> Delegation:
    """The same, re-targeted to the audience asked for: the parent's grant names one, so the child's must."""
    base = _delegation(self, grant)
    return Delegation(**{**base, "grant": {**base["grant"], "audience": AUD}})


def _widening_grant(self: Any) -> Grant:
    return {"scopes": ["read", "admin"], "valid_until": MOCK_NOW + 300.0, "depth": 1}


def _handshake_context(self: Any) -> HandshakeContext:
    return HandshakeContext(
        record="rec1",
        principal={"actor": "a"},
        audience={"protocol": "mcp", "target": AUD},
        task="",
        peer={},
        channel=MockChannel(),
        now=MOCK_NOW,
    )


def _sign_request(self: Any) -> PresentRequest:
    return make_request(request={"method": "GET", "url": AUD})


def _parent_grants(self: Any) -> list[Grant]:
    return [{"scopes": ["read", "write"], "audience": AUD, "valid_until": MOCK_NOW + 3600.0, "depth": 0}, {}]


def _needs_parent(self: Any) -> bool:
    return True


def _advisory_params(self: Any) -> dict[str, Any]:
    return {"a": "x"}


_BASE: dict[str, Any] = {"good_params": _token_params, "secrets": _secrets, "valid_inbound": _valid_inbound}
_WALLET: dict[str, Any] = {
    **_BASE,
    "delegation": _delegation,
    "widening_grant": _widening_grant,
    "make_handshake_context": _handshake_context,
    "evidence_inbound": _evidence_inbound,
}

#: The hooks of each reference scheme, by class name (what ``REGISTERED_HOOKS`` of the identity kit reads).
HOOKS: dict[str, dict[str, Any]] = {
    "Wallet": _WALLET,
    "Exchange": {
        **_WALLET,
        "delegation": _exchange_delegation,
        "needs_parent_evidence": _needs_parent,
        "parent_grants": _parent_grants,
    },
    "Signer": {**_BASE, "make_sign_request": _sign_request},
    "Advisory": {"good_params": _advisory_params, "valid_inbound": _valid_inbound},
}
