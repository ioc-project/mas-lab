#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kit is mutation-tested: each deliberately broken scheme must turn the named check red, with the named reason.

One mutant per assumption of the contract. ``Lean`` and ``Sound`` are the sound schemes the mutants break.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from identity_kit_bases import (
    AUD,
    MAIN,
    MAIN_GRANT,
    AdvisoryServer,
    ChallengingVerifier,
    Lean,
    Server,
    Sound,
    make_advisory_kit,
    make_kit,
    make_server_kit,
    make_verifier_kit,
)
from mas.library.standard.lib.identity.contract import (
    CAP_ISSUE,
    CAP_SIGN,
    CAP_VERIFY,
    ChallengeRequired,
    Delegation,
    Evidence,
    IdentityError,
    IdentityInfo,
    IdentityScheme,
    Inbound,
    Issuer,
    PresentRequest,
    Verified,
    Verifier,
)
from mas.runtime.secrets import current_resolver
from mas.testkit.contracts.identity import SchemeConformance
from mas.testkit.mocks.identity import CANARY, MOCK_NOW, bound_secrets


def lean(name: str, **members: Any) -> type[Lean]:
    return type(name, (Lean,), {"__module__": __name__, **members})


def sound(name: str, **members: Any) -> type[Sound]:
    return type(name, (Sound,), {"__module__": __name__, **members})


def verifier(name: str, **members: Any) -> type[ChallengingVerifier]:
    return type(name, (ChallengingVerifier,), {"__module__": __name__, **members})


def advisory(name: str, **members: Any) -> type[AdvisoryServer]:
    return type(name, (AdvisoryServer,), {"__module__": __name__, **members})


# --- mutants of a wallet of one ------------------------------------------------------------------


async def _host(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(headers={"Host": "evil.example"})


async def _meta(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(meta={"session": "s"})


async def _mutates(self: Lean, req: PresentRequest) -> Evidence:
    req["task"] = "changed"
    return Evidence(headers={"x-a": "b"})


async def _leaky_reason(self: Lean, req: PresentRequest) -> Evidence:
    raise IdentityError("refused", CANARY)


async def _payload(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(payload="wrapped", valid_until=req["now"] + 60)


async def _advertise_leak(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(advertise={"mcp.capabilities.experimental": {"k": CANARY}}, valid_until=req["now"] + 60)


async def _advertise_unknown(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(advertise={"mcp.capabilities.experimentl": {}}, valid_until=req["now"] + 60)


async def _wall_clock(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(headers={"x-a": "b"}, valid_until=time.time() + 60)


async def _any_phase(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(headers={"x-a": "b"})


async def _ignores_identity(self: Lean, req: PresentRequest) -> Evidence:
    return self.own(req)


async def _remembers(self: Lean, req: PresentRequest) -> Evidence:
    self.seen = current_resolver().reveal(self._token)
    return self.own(req)


class _Counter(Lean):
    n = 0

    async def present(self, req: PresentRequest) -> Evidence:
        self.n += 1
        return Evidence(headers={"x-n": str(self.n)}, valid_until=req["now"] + 60)


def _leaky_identities(self: Lean) -> Sequence[IdentityInfo]:
    return [IdentityInfo(id=MAIN, kind="agent", subject=CANARY, labels=[], status="active")]


def _twin_identities(self: Lean) -> Sequence[IdentityInfo]:
    info = IdentityInfo(id=MAIN, kind="agent", subject="", labels=[], status="active")
    return [info, info]


def _bad_status(self: Lean) -> Sequence[IdentityInfo]:
    return [IdentityInfo(id=MAIN, kind="agent", subject="", labels=[], status="maybe")]


def _selects_unlisted(self: Lean, req: PresentRequest) -> str | None:
    return "ghost"


def _select_mutates(self: Lean, req: PresentRequest) -> str | None:
    req["task"] = "changed"
    return MAIN


class _Drifting(Lean):
    calls = 0

    def select(self, req: PresentRequest) -> str | None:
        _Drifting.calls += 1
        return MAIN if _Drifting.calls % 2 else None


class _LeakyRepr(Lean):
    def __repr__(self) -> str:
        return f"LeakyRepr({CANARY})"


class _KeepsOnClass(Lean):
    """Keeps the revealed value where an instance scan does not look: a class attribute."""

    async def present(self, req: PresentRequest) -> Evidence:
        type(self).remembered = CANARY  # type: ignore[attr-defined]
        return await super().present(req)


_STASH: list[str] = []


class _KeepsInModule(Lean):
    """Keeps the revealed value in a module global, which neither the instance nor its class shows."""

    async def present(self, req: PresentRequest) -> Evidence:
        out = await super().present(req)
        _STASH[:] = [CANARY]
        return out


class _Signing(Lean):
    """Signs what it is given: the evidence is a digest of the request it was asked to sign."""

    capabilities = frozenset({CAP_SIGN})

    async def present(self, req: PresentRequest) -> Evidence:
        if req.get("phase") == "sign":
            digest = hashlib.sha256(json.dumps(req["request"], sort_keys=True).encode()).hexdigest()
            return Evidence(headers={"x-signature": digest})
        return await super().present(req)


class _ConstantSign(_Signing):
    """Returns the same evidence for every request: it signs nothing it was given."""

    async def present(self, req: PresentRequest) -> Evidence:
        if req.get("phase") == "sign":
            return Evidence(headers={"x-signature": "constant"})
        return await Lean.present(self, req)


class _Issuing(Lean, Issuer):
    """A sound issuer: one identity, a fixed subject, nothing registered."""

    capabilities = frozenset({CAP_ISSUE})

    def identities(self) -> Sequence[IdentityInfo]:
        return [{**dict(i), "subject": "did:kit:alice"} for i in super().identities()]  # type: ignore[misc]

    async def issue(self) -> dict[str, str]:
        return {MAIN: "did:kit:alice"}


class _IssuesUnlisted(_Issuing):
    async def issue(self) -> dict[str, str]:
        return {"ghost": "did:kit:alice"}


class _IssuesNothing(_Issuing):
    async def issue(self) -> dict[str, str]:
        return {}


class _IssueDrifts(_Issuing):
    calls = 0

    async def issue(self) -> dict[str, str]:
        type(self).calls += 1
        return {MAIN: f"did:kit:alice{self.calls}"}


class _IssueLeaks(_Issuing):
    async def issue(self) -> dict[str, str]:
        return {MAIN: "did:kit:" + current_resolver().reveal(self._token)}


class _IssueOtherSubject(_Issuing):
    async def issue(self) -> dict[str, str]:
        return {MAIN: "did:kit:bob"}


class _IssueNotAsync(_Issuing):
    def issue(self) -> dict[str, str]:  # type: ignore[override]
        return {MAIN: "did:kit:alice"}


class _BareDeclared(Lean):
    capabilities = frozenset({CAP_VERIFY})


class _UndeclaredVerifier(Lean, Verifier):
    async def verify(self, inbound: Any) -> Any:
        return {"subject": "u", "claims": {}, "source": "token"}


# --- mutants of the sound scheme -----------------------------------------------------------------


async def _delegate_widens(self: Sound, delegation: Delegation) -> IdentityInfo:
    return IdentityInfo(
        id="d-wide",
        kind="delegated",
        subject="u",
        labels=[],
        status="active",
        grant={"scopes": ["read", "write", "admin"], "valid_until": 1_000_300.0, "depth": 1},
        parent=MAIN,
    )


async def _delegate_no_grant(self: Sound, delegation: Delegation) -> IdentityInfo:
    info = await Sound.delegate(self, delegation)
    return IdentityInfo(**{k: v for k, v in info.items() if k != "grant"})  # type: ignore[typeddict-item]


async def _delegate_refuses(self: Sound, delegation: Delegation) -> IdentityInfo:
    raise IdentityError("refused", "no_delegation")


class _Fresh(Sound):
    n = 0

    async def delegate(self, delegation: Delegation) -> IdentityInfo:
        info = await Sound.delegate(self, delegation)
        self.n += 1
        return IdentityInfo(**{**info, "id": f"d-{self.n}"})  # type: ignore[typeddict-item]


async def _acts_as_itself(self: Sound, req: PresentRequest) -> Evidence:
    out = dict(await Sound.present(self, req))
    if req.get("identity", MAIN) != MAIN:
        out["headers"] = dict(self.own(req)["headers"])
    return out


def _derived_outlives(self: Sound, req: PresentRequest, grant: Any) -> dict[str, Any]:
    return {"scopes": ["read"], "audience": "https://other.example", "valid_until": req["now"] + 60, "depth": 1}


def _revoked_derived_listed_active(self: Sound) -> Sequence[IdentityInfo]:
    return [{**info, "status": "active"} for info in Lean.identities(self)] + [  # type: ignore[misc]
        {**info, "status": "active"} for info in self.derived.values()
    ]


async def _revoke_noop(self: Sound, ref: str) -> None:
    return None


async def _verify_refuses_all(self: Sound, inbound: Inbound) -> Verified:
    raise IdentityError("refused", "everything")


async def _verify_ignores_audience(self: Sound, inbound: Inbound) -> Verified:
    if not inbound.get("headers"):
        raise IdentityError("refused", "no_credential")
    return {"subject": "u", "claims": {}, "source": "token"}


async def _verify_no_credential_check(self: Sound, inbound: Inbound) -> Verified:
    if inbound.get("audience", {}).get("target") != AUD:
        raise IdentityError("refused", "wrong_audience")
    return {"subject": "u", "claims": {}, "source": "token"}


async def _verify_echoes_header(self: Sound, inbound: Inbound) -> Verified:
    return {"subject": "u", "claims": {"seen": inbound["headers"]["authorization"]}, "source": "token"}


async def _leaky_describe(self: Sound, ref: str) -> Any:
    return {"facts": {"token": CANARY}}


async def _handshakes_after_revoke(self: Sound, ctx: Any) -> Evidence:
    return Evidence(meta={"x/session": "s1"})


async def _verify_everyone(self: Lean, inbound: Inbound) -> Verified:
    return {"subject": "anyone", "claims": {}, "source": "token"}


async def _verify_always_challenges(self: Lean, inbound: Inbound) -> Verified:
    raise ChallengeRequired({"nonce": "n1", "audience": AUD})


# --- mutants of the invariant checks --------------------------------------------------------------


async def _entropy(self: Lean, req: PresentRequest) -> Evidence:
    uuid.uuid4()  # a unique id drawn instead of derived from request_id and now
    return self.own(req)


async def _raises_on_odd_input(self: Lean, req: PresentRequest) -> Evidence:
    if not req["audience"]["protocol"]:
        raise ValueError("empty protocol")  # a bare exception for a well-typed request
    return self.own(req)


async def _absolute_expiry(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(headers={"authorization": "Bearer t"}, valid_until=MOCK_NOW + 60, reusable=True)


class _Stale(Lean):
    held: Evidence | None = None

    async def present(self, req: PresentRequest) -> Evidence:
        if self.held is None:
            self.held = self.own(req)
        return self.held  # served for ever, whatever the clock says


class _Drift(Lean):
    uses = 0

    def identities(self) -> Sequence[IdentityInfo]:
        return [{**info, "labels": [f"u{self.uses}"]} for info in super().identities()]  # type: ignore[misc]

    async def present(self, req: PresentRequest) -> Evidence:
        self.uses += 1
        return self.own(req)


async def _peer_dependent(self: Lean, req: PresentRequest) -> Evidence:
    ext = ",".join(req.get("peer", {}).get("extensions", []))
    return Evidence(headers={"x-ext": ext or "-"}, valid_until=req["now"] + 60, reusable=True)


async def _task_dependent(self: Lean, req: PresentRequest) -> Evidence:
    return Evidence(headers={"x-task": req["task"]}, valid_until=req["now"] + 60, reusable=True, scope="audience")


class _Racy(Lean):
    """Reads the request, yields to the loop, then answers from what it kept: another request overwrites it."""

    current = ""

    async def present(self, req: PresentRequest) -> Evidence:
        self.current = req["task"]
        await asyncio.sleep(0)
        return Evidence(headers={"x-task": self.current}, valid_until=req["now"] + 60, reusable=True)


class _Memo(Lean):
    def __init__(self) -> None:
        super().__init__()
        self.memo: dict[Any, Evidence] = {}

    async def present(self, req: PresentRequest) -> Evidence:
        key = (req["task"], req["now"], req["principal"].get("session"), req["audience"]["target"])
        return self.memo.setdefault(key, self.own(req))


async def _racy_verify(self: ChallengingVerifier, inbound: Inbound) -> Verified:
    headers = inbound.get("headers", {})
    if "n" not in headers:
        return await ChallengingVerifier.verify(self, inbound)
    if headers["n"] not in self.live:
        raise IdentityError("refused", self.replay_reason)
    await asyncio.sleep(0)  # checked, then spent: a second answer gets in between
    self.live.pop(headers["n"], None)
    return Verified(subject="u", claims={}, source="token")


async def _payload_verifies(self: ChallengingVerifier, inbound: Inbound) -> Verified:
    if "n" not in inbound.get("headers", {}) and inbound.get("payload"):
        return Verified(subject="u", claims={}, source="token", payload="hello")
    return await ChallengingVerifier.verify(self, inbound)


async def _any_bearer(self: Server, inbound: Inbound) -> Verified:
    if not inbound.get("headers", {}).get("authorization"):
        raise IdentityError("refused", "no_credential")
    if inbound.get("audience", {}).get("target") != AUD:
        raise IdentityError("refused", "wrong_audience")
    return Verified(subject="u", claims={}, source="token")  # any credential at all


class _Poisoned(Server):
    def __init__(self) -> None:
        self.strikes = 0

    async def verify(self, inbound: Inbound) -> Verified:
        if self.strikes > 5:
            raise IdentityError("refused", "locked")
        try:
            return await Server.verify(self, inbound)
        except IdentityError:
            self.strikes += 1  # an anonymous caller spends the real caller's budget
            raise


async def _verify_mutates(self: Server, inbound: Inbound) -> Verified:
    out = await Server.verify(self, inbound)
    inbound["session"] = "touched"  # type: ignore[typeddict-item]
    return out


async def _verify_keys_values(self: Server, inbound: Inbound) -> Verified:
    out = await Server.verify(self, inbound)
    out["credential_keys"] = ["authorization-not-carried"]
    return out


class MetaServer(Server):
    """The credential rides nested in metadata (as on an A2A message), single use: the real one passes once."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    async def verify(self, inbound: Inbound) -> Verified:
        token = inbound.get("meta", {}).get("a2a", {}).get("token")
        if not isinstance(token, str) or not token:
            raise IdentityError("refused", "no_credential")
        if token != ACCEPTED_META or token in self.used:
            raise IdentityError("refused", "invalid_token")
        self.used.add(token)
        if inbound.get("audience", {}).get("target") != AUD:
            raise IdentityError("refused", "wrong_audience")
        return Verified(subject="u", claims={}, source="token", credential_keys=["a2a"])


class MetaAny(MetaServer):
    """Accepts any token when only metadata carries the credential."""

    async def verify(self, inbound: Inbound) -> Verified:
        token = inbound.get("meta", {}).get("a2a", {}).get("token")
        if not isinstance(token, str) or not token:
            raise IdentityError("refused", "no_credential")
        return Verified(subject="u", claims={}, source="token", credential_keys=["a2a"])


ACCEPTED_META = "meta-token-1"


def make_meta_kit(cls: type[MetaServer]) -> SchemeConformance:
    class Kit(SchemeConformance):
        def make_scheme(self) -> IdentityScheme:
            return cls()

        def good_params(self) -> dict[str, Any]:
            return {"a": "x"}

        def valid_inbound(self, scheme: IdentityScheme, audience: str | None = None) -> Inbound | None:
            return Inbound(
                direction="request",
                protocol="a2a",
                headers={},
                meta={"a2a": {"token": ACCEPTED_META, "n": 1}},
                audience={"protocol": "a2a", "target": audience or AUD},
            )

    return Kit()


class _Toggle(Sound):
    async def revoke(self, ref: str) -> None:
        if ref in self.revoked_ids:
            self.revoked_ids.discard(ref)  # revoking twice brings it back
        else:
            self.revoked_ids.add(ref)


async def _revoke_ignores_ref(self: Sound, ref: str) -> None:
    self.revoked_ids.add(MAIN)


async def _describe_ignores_ref(self: Sound, ref: str) -> Any:
    return {"facts": {"scheme": "sound"}}


async def _delegate_loose(self: Sound, delegation: Delegation) -> IdentityInfo:
    grant = delegation.get("grant", {})
    if not set(grant.get("scopes", [])) <= set(MAIN_GRANT["scopes"]):  # type: ignore[arg-type]
        raise IdentityError("refused", "delegation_widens")
    info = IdentityInfo(  # the scopes are checked and nothing else: not the expiry, not the depth
        id=f"d-{abs(hash(repr(sorted(grant.items())))) % 10**8}",
        kind="delegated",
        subject="",
        labels=[],
        status="active",
        grant=dict(grant),
        parent=delegation.get("identity", MAIN),
    )
    self.derived.setdefault(info["id"], info)
    return info


class ExpiringServer(Server):
    """Accepts ``Bearer exp-<epoch>`` until that epoch, by the host's clock."""

    ignore_clock = False

    async def verify(self, inbound: Inbound) -> Verified:
        token = inbound.get("headers", {}).get("authorization", "")
        try:
            until = int(token.removeprefix("Bearer exp-"))
        except ValueError:
            raise IdentityError("refused", "invalid_token") from None
        if not token.startswith("Bearer exp-"):
            raise IdentityError("refused", "invalid_token")
        if inbound.get("audience", {}).get("target") != AUD:
            raise IdentityError("refused", "wrong_audience")
        if not self.ignore_clock and float(inbound.get("now", 0)) >= until:
            raise IdentityError("expired")
        return Verified(subject="u", claims={}, source="token")


def make_expiring_kit(cls: type[ExpiringServer]) -> SchemeConformance:
    until = int(MOCK_NOW) + 600

    def made(target: str) -> Inbound:
        return Inbound(
            direction="request",
            headers={"authorization": f"Bearer exp-{until}"},
            audience={"protocol": "mcp", "target": target},
        )

    class Kit(SchemeConformance):
        def make_scheme(self) -> IdentityScheme:
            return cls()

        def good_params(self) -> dict[str, Any]:
            return {"a": "x"}

        def valid_inbound(self, scheme: IdentityScheme, audience: str | None = None) -> Inbound:
            return made(audience or AUD)

        def expiry_probe(self, scheme: IdentityScheme) -> tuple[Inbound, float]:
            return made(AUD), float(until)

    return Kit()


VerifiesEveryone = type(
    "VerifiesEveryone",
    (Lean, Verifier),
    {"__module__": __name__, "capabilities": frozenset({CAP_VERIFY}), "verify": _verify_everyone},
)
ChallengesWithoutHook = type(
    "ChallengesWithoutHook",
    (Lean, Verifier),
    {"__module__": __name__, "capabilities": frozenset({CAP_VERIFY}), "verify": _verify_always_challenges},
)

VF = "test_delegated_evidence_is_bound_and_value_free"
ACCEPTS = "test_a_verifier_accepts_its_valid_inbound"
NOTVALID = "test_a_verifier_refuses_what_is_not_valid"
NOCRED = "test_verify_refuses_an_inbound_without_a_credential"
CHK = "test_challenges_are_single_use_and_audience_bound"
WALLET = "test_the_wallet_lists_value_free_identities"
SELECT = "test_select_names_a_listed_identity_and_presents_nothing"
SHOWS = "test_present_shows_the_identity_it_is_asked_for"
PURE = "test_present_is_pure_given_params_and_request"

# (mutant, the check that must turn red, a fragment of the reason it gives)
CASES: list[tuple[type, str, str]] = [
    # the wallet
    (lean("LeakyIdentities", identities=_leaky_identities), WALLET, "show a secret"),
    (lean("TwinIdentities", identities=_twin_identities), WALLET, "unique"),
    (lean("BadStatus", identities=_bad_status), WALLET, "identity_status_bad"),
    (lean("SelectsUnlisted", select=_selects_unlisted), SELECT, "does not list"),
    (lean("SelectMutates", select=_select_mutates), SELECT, "mutated"),
    (_Drifting, SELECT, "differs"),
    (lean("IgnoresIdentity", present=_ignores_identity), SHOWS, "does not hold"),
    (lean("Remembers", present=_remembers), "test_no_revealed_secret_is_kept_on_the_object", "keeps a revealed"),
    (_LeakyRepr, "test_errors_are_value_free", "repr of the scheme"),
    # deterministic present
    (lean("WallClock", present=_wall_clock), PURE, "wall clock"),
    (_Counter, PURE, "same instance is asked twice"),
    (lean("Mutates", present=_mutates), PURE, "mutated its request"),
    (lean("NoGoodParams", kit_no_good_params=True), "test_from_spec_rejects_bad_params", "good_params"),
    # output shape
    (lean("HostHeader", present=_host), "test_present_output_is_valid", "header_denied"),
    (lean("BadMeta", present=_meta), "test_present_output_is_valid", "meta_key_not_namespaced"),
    (lean("PayloadOnMcp", present=_payload), "test_present_output_is_valid", "payload_unsupported"),
    (lean("AdvertiseUnknown", present=_advertise_unknown), "test_present_output_is_valid", "advertise_section"),
    (lean("AdvertiseLeaks", present=_advertise_leak), "test_present_output_is_valid", "advertise shows a secret"),
    (lean("LeakyReason", present=_leaky_reason), "test_errors_are_value_free", "shows a value"),
    (lean("LenientSpec", from_spec=classmethod(lambda cls, p: cls())), "test_from_spec_rejects_bad_params", "accepted"),
    (lean("BadSchema", PARAMS_SCHEMA={"type": "object", "required": 5}), "test_declares_the_contract", "valid JSON"),
    (lean("SignsUndeclared", present=_any_phase), "test_sign_phase_is_honest", "sign capability"),
    (_KeepsInModule, "test_no_revealed_secret_is_kept_on_the_object", "module global"),
    (_ConstantSign, "test_sign_is_exercised", "signs nothing"),
    (_KeepsOnClass, "test_no_revealed_secret_is_kept_on_the_object", "keeps a revealed secret"),
    # capability honesty
    (_BareDeclared, "test_capability_honesty_both_ways", "capability 'verify'"),
    (_UndeclaredVerifier, "test_capability_honesty_both_ways", "capability 'verify'"),
    # evidence bound to the challenge and the audience
    (verifier("ReplayReason", replay_reason="replayed"), CHK, "uniform"),
    (verifier("ReusedNonce", fixed_nonce=True), CHK, "issued twice"),
    (verifier("NoSizeCap", cap_size=False), CHK, "oversized"),
    (verifier("CarryLeak", carry_leak=True), CHK, "carry shows a secret"),
    (verifier("EchoWire", echo_wire=True), CHK, "echoed"),
    (verifier("AcceptedTwice", spend_nonce=False), CHK, "accepted twice"),
    (verifier("AcceptedElsewhere", bind_audience=False), CHK, "for another audience"),
    (verifier("LeaksPayload", leak_payload=True), "test_a_verified_payload_never_holds_the_credential", "credential"),
    (verifier("KeepsWrapper", keep_wrapper=True), "test_a_verified_payload_never_holds_the_credential", "wrapper"),
    (verifier("NoHooks", kit_hooks=False), CHK, "challenge_inbound"),
    (verifier("NoAnswer", kit_hooks="no_answer"), CHK, "answer_challenge"),
    (verifier("NoOversized", kit_hooks="no_oversized"), CHK, "oversized_answer"),
    (VerifiesEveryone, NOCRED, "no credential"),
    (ChallengesWithoutHook, NOCRED, "challenge_inbound"),
    # advisory challenges
    (advisory("AdvisoryNonce", nonce=True), "test_an_advisory_challenge_is_static_and_value_free", "nonce"),
    (advisory("AdvisoryEcho", echo_header=True), "test_an_advisory_challenge_is_static_and_value_free", "echoes"),
    (advisory("AdvisoryDrift", drift=True), "test_an_advisory_challenge_is_static_and_value_free", "differs"),
    (
        advisory("AdvisoryOther", names_other_audience=True),
        "test_an_advisory_challenge_is_static_and_value_free",
        "another audience",
    ),
    # delegation
    (sound("DelegateWidens", delegate=_delegate_widens), "test_delegation_only_narrows", "widens"),
    (sound("DelegateNoGrant", delegate=_delegate_no_grant), "test_delegation_only_narrows", "its own"),
    (sound("DelegateRefuses", delegate=_delegate_refuses), "test_a_delegating_scheme_delegates", "never delegates"),
    (_Fresh, "test_a_delegation_is_deterministic", "same identity"),
    (sound("ActsAsItself", present=_acts_as_itself), "test_a_delegation_acts_as_the_parent", "own credential"),
    (sound("GrantWrongAudience", child_grant=_derived_outlives), VF, "another audience"),
    (sound("AcceptsAnyAudience", verify=_verify_ignores_audience), VF, "accepted for another"),
    (
        sound("ChildSurvivesParent", _revoked=lambda self, identity: identity in self.revoked_ids),
        "test_revoking_a_parent_revokes_what_it_derived",
        "still presents",
    ),
    # verify
    (sound("VerifyNeedsHeaders", verify=_verify_ignores_audience), NOTVALID, "another audience"),
    (sound("VerifyNoCredentialCheck", verify=_verify_no_credential_check), NOTVALID, "credential removed"),
    (sound("VerifyRefusesItsOwn", verify=_verify_refuses_all), ACCEPTS, "refused its own valid inbound"),
    (sound("VerifyEchoesHeader", verify=_verify_echoes_header), ACCEPTS, "echoed the credential"),
    (sound("LeakyDescribe", describe=_leaky_describe), "test_describe_is_public", "shows a secret"),
    # revocation
    (sound("RevokeNoop", revoke=_revoke_noop), "test_a_revoked_identity_refuses_everything", "listed as revoked"),
    (
        sound("HandshakesAfterRevoke", handshake=_handshakes_after_revoke),
        "test_a_revoked_identity_refuses_everything",
        "handshakes",
    ),
    (
        sound("ListsRevokedAsActive", identities=_revoked_derived_listed_active),
        "test_a_revoked_identity_refuses_everything",
        "listed as revoked",
    ),
    # invariants
    (lean("DrawsEntropy", present=_entropy), "test_nothing_draws_randomness_outside_verify", "drew randomness"),
    (lean("RaisesOnOddInput", present=_raises_on_odd_input), "test_present_survives_hostile_requests", "ValueError"),
    (lean("AbsoluteExpiry", present=_absolute_expiry), "test_present_survives_hostile_requests", "valid_until"),
    (_Stale, "test_a_later_clock_never_gets_stale_evidence", "past due"),
    (_Drift, "test_presenting_does_not_change_the_wallet", "changed the wallet"),
    (lean("PeerDependent", present=_peer_dependent), "test_reusable_evidence_depends_only_on_its_cache_key", "peer"),
    (lean("TaskDependent", present=_task_dependent), "test_reusable_evidence_depends_only_on_its_cache_key", "task"),
    (_Racy, "test_concurrent_presentations_do_not_interfere", "one loop"),
    (_Memo, "test_a_wallet_presents_in_bounded_memory", "bound the cache"),
    (
        verifier("RacyVerify", verify=_racy_verify),
        "test_a_challenge_answer_is_accepted_once_under_concurrency",
        "accepted 8 times",
    ),
    (
        verifier("KeepsEveryNonce", bound_live=False),
        "test_a_verifier_issues_challenges_in_bounded_memory",
        "keeps every challenge",
    ),
    (
        verifier("PayloadVerifies", verify=_payload_verifies),
        "test_garbage_never_verifies_and_never_poisons_the_verifier",
        "random text",
    ),
    (
        type("AnyBearer", (Server,), {"__module__": __name__, "verify": _any_bearer}),
        "test_a_tampered_credential_is_refused",
        "altered",
    ),
    (
        type("AnyBearerToo", (Server,), {"__module__": __name__, "verify": _any_bearer}),
        "test_garbage_never_verifies_and_never_poisons_the_verifier",
        "random text",
    ),
    (MetaAny, "test_a_tampered_credential_is_refused", "altered"),
    (MetaAny, "test_garbage_never_verifies_and_never_poisons_the_verifier", "random text"),
    (_Poisoned, "test_garbage_never_verifies_and_never_poisons_the_verifier", "valid caller"),
    (
        type("VerifyMutates", (Server,), {"__module__": __name__, "verify": _verify_mutates}),
        "test_verify_leaves_its_input_alone_and_names_only_keys",
        "mutated",
    ),
    (
        type("KeysValues", (Server,), {"__module__": __name__, "verify": _verify_keys_values}),
        "test_verify_leaves_its_input_alone_and_names_only_keys",
        "credential_keys",
    ),
    (
        type("IgnoresClock", (ExpiringServer,), {"__module__": __name__, "ignore_clock": True}),
        "test_a_verifier_refuses_an_expired_credential",
        "after its expiry",
    ),
    (_Toggle, "test_revocation_is_final_and_idempotent", "shown again"),
    (_IssuesUnlisted, "test_issue_names_each_listed_identity_once_and_changes_nothing", "only identities"),
    (_IssuesNothing, "test_issue_names_each_listed_identity_once_and_changes_nothing", "at least one"),
    (_IssueDrifts, "test_issue_names_each_listed_identity_once_and_changes_nothing", "different subjects"),
    (_IssueLeaks, "test_issue_names_each_listed_identity_once_and_changes_nothing", "shows a secret"),
    (_IssueOtherSubject, "test_an_issued_subject_is_the_subject_the_wallet_lists", "different subjects"),
    (_IssueNotAsync, "test_capability_honesty_both_ways", "issue must be async"),
    (
        sound("RevokeIgnoresRef", revoke=_revoke_ignores_ref),
        "test_revoke_names_its_identity",
        "revoke ignores its ref",
    ),
    (
        sound("DescribeIgnoresRef", describe=_describe_ignores_ref),
        "test_describe_names_its_identity",
        "describe ignores its ref",
    ),
    (sound("DelegatesLoosely", delegate=_delegate_loose), "test_a_delegation_that_would_widen_is_refused", "widens"),
    (
        sound("ChainWithoutCap", delegate=_delegate_loose),
        "test_a_delegation_chain_stops_at_the_depth_cap",
        "MAX_DELEGATION_DEPTH",
    ),
]


def _kit_for(cls: type) -> SchemeConformance:
    if issubclass(cls, ChallengingVerifier):
        return make_verifier_kit(cls)
    if issubclass(cls, AdvisoryServer):
        return make_advisory_kit(cls)
    if issubclass(cls, ExpiringServer):
        return make_expiring_kit(cls)
    if issubclass(cls, MetaServer):
        return make_meta_kit(cls)
    if issubclass(cls, Server):
        return make_server_kit(cls)
    return make_kit(cls)  # type: ignore[arg-type]


@pytest.mark.parametrize(("cls", "check", "why"), CASES, ids=[f"{c.__name__}-{k}" for c, k, _ in CASES])
def test_a_broken_scheme_turns_its_check_red(cls: type, check: str, why: str) -> None:
    kit = _kit_for(cls)
    with bound_secrets(kit.secrets()), pytest.raises(AssertionError, match=why):
        getattr(kit, check)()


@pytest.mark.parametrize("cls", [Lean, Sound, ExpiringServer, MetaServer, _Issuing], ids=lambda c: c.__name__)
def test_the_sound_schemes_pass_every_check(cls: type) -> None:
    kit = _kit_for(cls)
    with bound_secrets(kit.secrets()):
        for name in dir(kit):
            if name.startswith("test_"):
                getattr(kit, name)()


def test_a_scheme_that_signs_what_it_is_given_passes_the_sign_check() -> None:
    kit = make_kit(_Signing)
    with bound_secrets(kit.secrets()):
        kit.test_sign_is_exercised()
        kit.test_no_revealed_secret_is_kept_on_the_object()


# --- what a scheme is held to follows what it declares -----------------------------------------------------------


def _subject_of(cls: type) -> Any:
    from mas.testkit.contracts.identity_scheme import IdentitySchemeSubject

    kit = _kit_for(cls)
    hooks = {k: v for k, v in vars(type(kit)).items() if callable(v) and not k.startswith("__") and k != "make_scheme"}
    return IdentitySchemeSubject(lambda **kw: cls(), cls.__name__, hooks)


def _outside(cls: type) -> tuple[set[str], list[tuple[str, str]]]:
    from mas.testkit.contracts.base import OUTSIDE_CONTRACT
    from mas.testkit.contracts.identity_scheme import run_invariants

    rows = run_invariants(_subject_of(cls))
    return set(OUTSIDE_CONTRACT), [(i, v) for i, _, v, _ in rows if v != "ok"]


def test_a_wallet_that_declares_no_capability_is_not_held_to_verifying_revoking_or_delegating() -> None:
    outside, red = _outside(Lean)
    assert red == []
    assert {"IS-13", "IS-10", "IS-02", "IS-45", "IS-07", "IS-27", "IS-53"} <= outside
    assert not outside & {"IS-35", "IS-36", "IS-52"}  # it presents: the wallet checks hold


def test_a_scheme_that_declares_every_capability_but_sign_is_held_to_them() -> None:
    outside, red = _outside(Sound)
    assert red == []
    assert not outside & {"IS-02", "IS-07", "IS-10", "IS-27", "IS-43"}
    assert "IS-45" in outside
