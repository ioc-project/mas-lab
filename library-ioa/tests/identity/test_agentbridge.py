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
from library_ioa.plugins.identity.agentbridge import (
    JTI_MAX,
    PROOF_MAGIC,
    AgentBridge,
    SeenNonces,
    issue_binding,
    looks_like_proof,
    seal,
)
from library_ioa.plugins.identity.did_key import b64, did_of, public_key_of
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


def _scheme(key: Ed25519PrivateKey = ME, **extra: Any) -> AgentBridge:
    return AgentBridge.from_spec({**PARAMS, "key": SecretRef(name="k"), **extra})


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


class TestAgentBridgeConformance(SchemeConformance):
    canary = _pem(ME)  # the key itself: the kit looks for it in every output

    def make_scheme(self) -> IdentityScheme:
        return AgentBridge.from_spec(self.good_params())

    def good_params(self) -> dict[str, Any]:
        return dict(HOUR)

    def secrets(self) -> dict[str, str]:
        return {"me": self.canary}

    def valid_inbound(self, scheme: IdentityScheme, audience: str | None = None) -> Inbound:
        holder = AgentBridge.from_spec({**HOUR, "audience": audience or AUD})
        evidence = asyncio.run(holder.present(make_request()))
        return Inbound(
            direction="request", headers=evidence["headers"], audience={"protocol": "x", "target": audience or AUD}
        )

    def message_inbound(self, scheme: IdentityScheme) -> Inbound:
        with bound_secrets({"o": _pem(OTHER)}):
            sender = AgentBridge.from_spec({**HOUR, "key": SecretRef(name="o")})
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
    for key in (OTHER, STRANGER):
        assert _verify(_show(key))["subject"] == did_of(key)


def test_the_scheme_says_it_admits_any_holder_so_the_host_asks_for_a_policy() -> None:
    assert AgentBridge.ADMITS_ANY_HOLDER is True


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


def test_the_members_and_humans_params_are_gone_and_are_refused_not_ignored() -> None:
    for gone in ({"members": [did_of(ME)]}, {"humans": [did_of(ME)]}):
        with pytest.raises(IdentityError) as refused:
            AgentBridge.from_spec({**PARAMS, **gone})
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


def _opener() -> AgentBridge:
    return AgentBridge.from_spec({"key": SecretRef(name="k")})


def test_a_message_sealed_by_the_rust_crate_opens() -> None:
    sender = did_of(RUST_KEY)
    with bound_secrets({"k": _pem(RECEIVER)}):
        assert _opener().open_seal(RUST_ENVELOPE, RUST_AT) == (sender, b"task: hello", "")


def test_a_replayed_or_stale_seal_is_refused() -> None:
    with bound_secrets({"k": _pem(RECEIVER)}):
        first = _opener()
        first.open_seal(RUST_ENVELOPE, RUST_AT)
        for scheme, at in ((first, RUST_AT), (_opener(), RUST_AT + 301)):
            with pytest.raises(ValueError):
                scheme.open_seal(RUST_ENVELOPE, at)


def test_a_forged_or_misaddressed_seal_is_refused() -> None:
    forged = RUST_ENVELOPE.replace(b"dGFzazogaGVsbG8=", b"dGFzazogaGVsbG9=")
    with bound_secrets({"k": _pem(RECEIVER)}):
        with pytest.raises(ValueError, match="forged"):
            _opener().open_seal(forged, RUST_AT)
    with bound_secrets({"k": _pem(RUST_KEY)}):  # the seal names the other key
        with pytest.raises(ValueError, match="another agent"):
            _opener().open_seal(RUST_ENVELOPE, RUST_AT)


def test_a_sealed_message_round_trips_between_two_schemes() -> None:
    with bound_secrets({"a": _pem(ME), "b": _pem(RUST_KEY)}):
        a = AgentBridge.from_spec({"key": SecretRef(name="a")})
        b = AgentBridge.from_spec({"key": SecretRef(name="b")})
        wire = a.seal(b"hi", did_of(RUST_KEY), 1000.0)
        assert looks_like_proof(wire)
        assert b.open_seal(wire, 1010.0) == (did_of(ME), b"hi", "")


def test_the_key_is_also_a_base64_seed() -> None:
    seed = ME.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    with bound_secrets({"k": base64.b64encode(seed).decode()}):
        assert _scheme().identities()[0]["subject"] == did_of(ME)
    for bad in (base64.b64encode(seed[:16]).decode(), "not base64 !"):
        with bound_secrets({"k": bad}), pytest.raises(IdentityError):
            _scheme().identities()


def _sealed_inbound(sender: Ed25519PrivateKey, body: bytes = b"task: hello", **extra: Any) -> Inbound:
    with bound_secrets({"s": _pem(sender)}):
        wire = AgentBridge.from_spec({"key": SecretRef(name="s")}).seal(body, did_of(ME), MOCK_NOW)
    return Inbound(
        direction="request",
        payload=wire.decode(),
        now=MOCK_NOW,
        audience={"protocol": "a2a", "target": AUD},
        **extra,
    )


def test_verify_opens_a_sealed_message_and_returns_the_task_without_the_envelope() -> None:
    with bound_secrets({"k": _pem(ME)}):
        verified = _verify(_sealed_inbound(OTHER))
    assert verified["subject"] == did_of(OTHER)
    assert verified["payload"] == "task: hello"


def test_verify_opens_a_sealed_message_from_any_key_and_names_it() -> None:
    """Who may call is for a policy: the scheme says whose key signed the envelope."""
    with bound_secrets({"k": _pem(ME)}):
        assert _verify(_sealed_inbound(STRANGER))["subject"] == did_of(STRANGER)


def test_verify_refuses_plain_text_with_no_credential() -> None:
    plain = Inbound(
        direction="request", payload="task: hello", now=MOCK_NOW, audience={"protocol": "a2a", "target": AUD}
    )
    with bound_secrets({"k": _pem(ME)}):
        with pytest.raises(IdentityError):
            _verify(plain)


def test_present_seals_the_message_text_to_seal_to_and_names_the_did() -> None:
    with bound_secrets({"s": _pem(ME)}):
        sender = AgentBridge.from_spec({"key": SecretRef(name="s"), "seal_to": did_of(OTHER)})
        evidence = asyncio.run(
            sender.present(
                {"now": MOCK_NOW, "audience": {"protocol": "a2a", "target": AUD}, "request": {"body_text": "hello"}}  # type: ignore[typeddict-item]
            )
        )
    assert looks_like_proof(evidence["payload"].encode())
    assert evidence["meta"] == {"mas/message-metadata": {"a2a-dst-did": did_of(OTHER)}}
    assert evidence["reusable"] is False


# --- the downgrade, the missing body, the malformed envelope, the audience, the replay cache -------------------------


def _bearer_with_payload() -> Inbound:
    return Inbound(**{**_show(OTHER), "payload": "task: hello"})  # type: ignore[typeddict-item]


def test_a_bearer_with_any_payload_is_refused_when_a_seal_is_required_and_taken_otherwise() -> None:
    inbound = _bearer_with_payload()
    assert _verify(inbound)["subject"] == did_of(OTHER)  # a plain scheme takes a bearer: it is not bound to the body
    for extra in ({"require_seal": True}, {"seal_to": did_of(OTHER)}):
        with pytest.raises(IdentityError) as refused:
            _verify(inbound, **extra)
        assert refused.value.reason == "seal_required", extra
    assert _verify(inbound, seal_to=did_of(OTHER), require_seal=False)  # an explicit choice wins


def test_a_scheme_that_seals_never_falls_back_to_the_bearer_for_want_of_a_body() -> None:
    request = {"now": MOCK_NOW, "audience": {"protocol": "a2a", "target": AUD}}
    with bound_secrets({"s": _pem(ME)}):
        sender = AgentBridge.from_spec({"key": SecretRef(name="s"), "seal_to": did_of(OTHER), "audience": AUD})
        for sent in ({}, {"request": {}}, {"request": {"body_text": None}}, {"request": {"body_text": b"bytes"}}):
            with pytest.raises(IdentityError) as refused:
                asyncio.run(sender.present({**request, **sent}))  # type: ignore[arg-type]
            assert str(refused.value) == "unsatisfiable:no_body"


def _envelope(sender: Ed25519PrivateKey, payload: bytes) -> Inbound:
    """A signed envelope of a member whose signed part is ``payload``, whatever it is."""
    did = did_of(sender).encode()
    sig = b64(sender.sign(PROOF_MAGIC + b"\0" + did + b"\0" + payload)).encode()
    wire = PROOF_MAGIC + b"\n" + did + b"\n" + sig + b"\n" + payload
    return Inbound(
        direction="request", payload=wire.decode(), now=MOCK_NOW, audience={"protocol": "a2a", "target": AUD}
    )


def _sealed(**fields: object) -> bytes:
    body = {"jti": "j", "iat": int(MOCK_NOW), "aud": did_of(ME), "body": base64.b64encode(b"hi").decode(), **fields}
    return json.dumps(body).encode()


MALFORMED = {
    "a list": b"[1, 2]",
    "a string": b'"text"',
    "a number": b"5",
    "no jti": json.dumps({"iat": int(MOCK_NOW), "aud": did_of(ME), "body": ""}).encode(),
    "body is a number": _sealed(body=5),
    "body is a list": _sealed(body=["a"]),
    "body is no base64": _sealed(body="%%%"),
    "jti is a number": _sealed(jti=7),
    "iat is NaN": _sealed(iat=float("nan")),
    "iat is a bool": _sealed(iat=True),
    "jti is long": _sealed(jti="j" * (JTI_MAX + 1)),
    "no audience": _sealed(aud=""),
    "another audience": _sealed(aud=did_of(STRANGER)),
    "not json": b"{",
}


@pytest.mark.parametrize("case", list(MALFORMED))
def test_a_member_signed_envelope_that_is_not_a_seal_is_refused_as_an_identity_error(case: str) -> None:
    with bound_secrets({"k": _pem(ME)}), pytest.raises(IdentityError) as refused:
        _verify(_envelope(OTHER, MALFORMED[case]))
    assert refused.value.reason == "bad_seal"


def test_the_envelope_that_is_right_is_opened_so_the_refusals_above_are_the_changes() -> None:
    with bound_secrets({"k": _pem(ME)}):
        assert _verify(_envelope(OTHER, _sealed()))["payload"] == "hi"
        assert _verify(_envelope(OTHER, _sealed(jti="j" * JTI_MAX, body="")))


def test_a_seal_needs_an_audience() -> None:
    with pytest.raises(ValueError):
        seal(OTHER, "", b"hi", MOCK_NOW)


def test_the_replay_cache_is_bounded_and_forgets_what_is_stale() -> None:
    seen = SeenNonces(limit=2)
    seen.spend("a", "1", 1000.0)
    seen.spend("a", "2", 1000.0)
    with pytest.raises(ValueError, match="too many"):
        seen.spend("a", "3", 1000.0)  # full: a new seal is refused, none is forgotten early
    with pytest.raises(ValueError, match="replay"):
        seen.spend("a", "1", 1001.0)
    seen.spend("a", "3", 1000.0 + 601)  # the old ones are stale by now, and gone
    assert len(seen) == 1


def test_a_scheme_whose_replay_cache_is_full_refuses_a_new_seal() -> None:
    with bound_secrets({"k": _pem(ME)}):
        scheme = _scheme()
        scheme._seen = SeenNonces(limit=1)
        asyncio.run(scheme.verify(_envelope(OTHER, _sealed(jti="1"))))["commit"]()  # type: ignore[typeddict-item]
        with pytest.raises(IdentityError):
            asyncio.run(scheme.verify(_envelope(OTHER, _sealed(jti="2"))))


def test_a_verified_binding_is_the_human_claim_and_no_binding_is_none() -> None:
    """Whether that human is trusted is for a policy; the scheme only reports who vouches for the sender."""
    human = Ed25519PrivateKey.generate()
    cert = issue_binding(human, did_of(OTHER), "agent", int(MOCK_NOW) + 300)
    bound = _envelope(OTHER, _sealed(body=base64.b64encode(cert + b"\nhi").decode()))
    with bound_secrets({"k": _pem(ME)}):
        assert _verify(bound)["claims"] == {"did": did_of(OTHER), "human": did_of(human)}
        assert _verify(_envelope(OTHER, _sealed(jti="k")))["claims"] == {"did": did_of(OTHER)}


# --- the nonce is spent only for a sender the policy accepted ----------------------------------------------------


async def _host(scheme: AgentBridge, inbound: Inbound, allow: set[str]) -> str:
    """What the identity layer does: verify, ask the policy, and only then commit."""
    verified = await scheme.verify(inbound)
    if verified["subject"] not in allow:
        return "denied"
    verified["commit"]()  # type: ignore[typeddict-item]
    return "ok"


def _host_run(scheme: AgentBridge, inbound: Inbound, allow: set[str]) -> str:
    return asyncio.run(_host(scheme, inbound, allow))


def test_a_valid_seal_from_an_unlisted_key_leaves_the_replay_cache_empty() -> None:
    with bound_secrets({"k": _pem(ME)}):
        scheme = _scheme()
        for _ in range(3):
            assert _host_run(scheme, _sealed_inbound(OTHER), {did_of(STRANGER)}) == "denied"
        assert len(scheme._seen) == 0


def test_an_accepted_seal_is_recorded_and_its_replay_is_refused() -> None:
    with bound_secrets({"k": _pem(ME)}):
        scheme = _scheme()
        inbound = _sealed_inbound(OTHER)
        assert _host_run(scheme, inbound, {did_of(OTHER)}) == "ok"
        assert len(scheme._seen) == 1
        with pytest.raises(IdentityError):
            _host_run(scheme, inbound, {did_of(OTHER)})  # the nonce is known: refused before the policy


def test_two_calls_of_one_seal_that_race_past_verify_spend_it_once() -> None:
    with bound_secrets({"k": _pem(ME)}):
        scheme = _scheme()
        inbound = _sealed_inbound(OTHER)
        first, second = (asyncio.run(scheme.verify(inbound)) for _ in range(2))
        first["commit"]()  # type: ignore[typeddict-item]
        with pytest.raises(IdentityError):
            second["commit"]()  # type: ignore[typeddict-item]


def test_a_flood_of_unlisted_seals_does_not_make_a_listed_seal_fail() -> None:
    with bound_secrets({"k": _pem(ME)}):
        scheme = _scheme()
        scheme._seen = SeenNonces(limit=5)
        for i in range(20):
            flood = _sealed_inbound(Ed25519PrivateKey.generate(), f"m{i}".encode())
            assert _host_run(scheme, flood, {did_of(OTHER)}) == "denied"
        assert _host_run(scheme, _sealed_inbound(OTHER), {did_of(OTHER)}) == "ok"
