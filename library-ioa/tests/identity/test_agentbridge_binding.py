#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The did-key human binding: the certificate of the AGNTCY agentbridge, issued, verified and carried in a seal."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from library_ioa.plugins.identity.agentbridge import (
    BINDING_MAGIC,
    BINDING_MAX_TTL,
    AgentBridge,
    SeenNonces,
    human_did,
    issue_binding,
    load_human_key,
    open_seal,
    seal,
    split_binding,
    verify_binding,
)
from library_ioa.plugins.identity.did_key import b64, did_of
from mas.library.standard.lib.identity.contract import IdentityError
from mas.runtime.secrets.ref import SecretRef
from mas.testkit.mocks.identity import bound_secrets

HUMAN = Ed25519PrivateKey.from_private_bytes(bytes(range(64, 96)))
AGENT = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
OTHER = Ed25519PrivateKey.from_private_bytes(bytes(range(32, 64)))
HUMAN_DID = "did:key:z6Mkgxj2R3HLtQRpPnvfvpuKEceSqf3tZHBjdmZ3fFz3JHGG"
NOT_AFTER = 1797340000
NOW = 1797333667.0
TO = did_of(OTHER)  # a seal is for one agent: the audience is never empty

# A certificate issued by the AGNTCY agentbridge (`issue_binding`) for HUMAN, AGENT and the name claude-code.
RUST_CERT = (
    b"POLIS-AGENT-BINDING/1\n"
    b"did:key:z6Mkgxj2R3HLtQRpPnvfvpuKEceSqf3tZHBjdmZ3fFz3JHGG\n"
    b"did:key:z6MkehRgf7yJbgaGfYsdoAsKdBPE3dj2CYhowQdcjqSJgvVd\n"
    b"claude-code\n"
    b"1797340000\n"
    b"2uv2x4lwihX8ULXUMyg7I90yHBv9gGS3KT9udoED6H4CLLf304qP5JtczR18xHgBJkzym1bEeYzd7tifM-Q6AA"
)
# `seal_and_sign` of the same agent over that certificate, a newline and "task: hello".
RUST_ENVELOPE = (
    b"POLIS-DID-PROOF/1\n"
    b"did:key:z6MkehRgf7yJbgaGfYsdoAsKdBPE3dj2CYhowQdcjqSJgvVd\n"
    b"7tEfwD3bONMqJV5FbpGbpdVtI_jsH0JVaCRj3g3CXN4hUD8G7jQqab63Dpy87ROPPrBpF-Y5m8_fKQ1mL792CQ\n"
    b'{"jti":"35aa9ad4-ea73-40e3-aef3-782712848aea","iat":1797333667,"aud":"","body":"UE9MSVMtQUdFTlQtQklORElORy8xCmRpZDprZXk6ejZNa2d4ajJSM0hMdFFScFBudmZ2cHVLRWNlU3FmM3RaSEJqZG1aM2ZGejNKSEdHCmRpZDprZXk6ejZNa2VoUmdmN3lKYmdhR2ZZc2RvQXNLZEJQRTNkajJDWWhvd1FkY2pxU0pndlZkCmNsYXVkZS1jb2RlCjE3OTczNDAwMDAKMnV2Mng0bHdpaFg4VUxYVU15ZzdJOTB5SEJ2OWdHUzNLVDl1ZG9FRDZINENMTGYzMDRxUDVKdGN6UjE4eEhnQkprenltMWJFZVl6ZDd0aWZNLVE2QUEKdGFzazogaGVsbG8="}'
)
RUST_AT = 1797333667.0


def _pem(key: Ed25519PrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def _openssh(key: Ed25519PrivateKey, passphrase: bytes | None = None) -> str:
    algorithm = serialization.BestAvailableEncryption(passphrase) if passphrase else serialization.NoEncryption()
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, algorithm).decode()


def _cert(human: Ed25519PrivateKey = HUMAN, agent: Ed25519PrivateKey = AGENT, not_after: int = NOT_AFTER) -> bytes:
    return issue_binding(human, did_of(agent), "claude-code", not_after)


def test_the_binding_issued_here_is_the_one_the_rust_crate_issues() -> None:
    assert _cert() == RUST_CERT
    assert did_of(HUMAN) == HUMAN_DID == human_did(_openssh(HUMAN))
    bound = verify_binding(RUST_CERT, NOW)
    assert (bound.human, bound.agent, bound.name, bound.not_after) == (
        HUMAN_DID,
        did_of(AGENT),
        "claude-code",
        NOT_AFTER,
    )


def test_a_binding_expires_but_only_after_its_time() -> None:
    assert verify_binding(RUST_CERT, NOT_AFTER)
    with pytest.raises(ValueError, match="expired"):
        verify_binding(RUST_CERT, NOT_AFTER + 1)


def test_a_changed_binding_does_not_verify() -> None:
    for old, new in (
        (b"claude-code", b"copilot"),
        (b"1797340000", b"1797349999"),
        (did_of(AGENT).encode(), did_of(OTHER).encode()),
        (HUMAN_DID.encode(), did_of(OTHER).encode()),  # the human named is not the one that signed
    ):
        with pytest.raises(ValueError):
            verify_binding(RUST_CERT.replace(old, new, 1), NOW)
    for bad in (b"", RUST_CERT[:-4], b"POLIS-AGENT-BINDING/1\n", RUST_CERT + b"\nextra", b"x" * 5000):
        with pytest.raises(ValueError):
            verify_binding(bad, NOW)


def test_a_binding_splits_from_the_message_after_it() -> None:
    assert split_binding(RUST_CERT + b"\ntask\nline two") == (RUST_CERT, b"task\nline two")
    assert split_binding(RUST_CERT + b"\n") == (RUST_CERT, b"")
    for bad in (RUST_CERT, RUST_CERT[:40], b"WRONG\na\nb\nc\n1\nd\nx"):
        with pytest.raises(ValueError):
            split_binding(bad)


def test_issuing_refuses_a_field_that_cannot_be_read_back() -> None:
    for agent, name in ((did_of(AGENT), ""), (did_of(AGENT), "a\nb"), (did_of(AGENT), "n" * 2000), ("did:web:x", "n")):
        with pytest.raises(ValueError):
            issue_binding(HUMAN, agent, name, NOT_AFTER)


def test_a_seal_made_by_the_rust_crate_with_a_binding_opens() -> None:
    # this envelope has no audience (it predates the rule that a seal names one): only the free function opens it
    assert open_seal(RUST_ENVELOPE, [did_of(AGENT)], "", RUST_AT, SeenNonces(), [HUMAN_DID]) == (
        did_of(AGENT),
        b"task: hello",
        HUMAN_DID,
    )
    with bound_secrets({"k": _pem(OTHER)}):  # a scheme opens only what is addressed to it
        scheme = AgentBridge.from_spec({"key": SecretRef(name="k"), "members": [did_of(AGENT)], "humans": [HUMAN_DID]})
        with pytest.raises(ValueError, match="another agent"):
            scheme.open_seal(RUST_ENVELOPE, RUST_AT)


def test_a_seal_with_a_binding_round_trips_and_a_human_list_decides() -> None:
    wire = seal(AGENT, TO, b"hi", NOW, binding=_cert())
    members = [did_of(AGENT)]
    assert open_seal(wire, members, "", NOW, SeenNonces()) == (did_of(AGENT), b"hi", HUMAN_DID)
    assert open_seal(wire, members, "", NOW, SeenNonces(), [HUMAN_DID])[2] == HUMAN_DID
    with pytest.raises(ValueError, match="not admitted"):
        open_seal(wire, members, "", NOW, SeenNonces(), [did_of(OTHER)])
    with pytest.raises(ValueError, match="binding required"):
        open_seal(seal(AGENT, TO, b"hi", NOW), members, "", NOW, SeenNonces(), [HUMAN_DID])
    assert open_seal(seal(AGENT, TO, b"hi", NOW), members, "", NOW, SeenNonces()) == (did_of(AGENT), b"hi", "")


def test_a_binding_for_another_agent_or_an_expired_one_is_refused_on_open() -> None:
    members = [did_of(AGENT), did_of(OTHER)]
    with pytest.raises(ValueError, match="another agent"):
        open_seal(seal(OTHER, TO, b"hi", NOW, binding=_cert()), members, "", NOW, SeenNonces())
    with pytest.raises(ValueError, match="expired"):
        open_seal(seal(AGENT, TO, b"hi", NOW, binding=_cert(not_after=int(NOW) - 1)), members, "", NOW, SeenNonces())


def test_a_refused_message_does_not_spend_its_nonce() -> None:
    wire = seal(AGENT, TO, b"hi", NOW, binding=_cert())
    seen = SeenNonces()
    with pytest.raises(ValueError):
        open_seal(wire, [did_of(AGENT)], "", NOW, seen, [did_of(OTHER)])
    assert len(seen) == 0
    assert open_seal(wire, [did_of(AGENT)], "", NOW, seen)[2] == HUMAN_DID


def _scheme(**extra: object) -> AgentBridge:
    return AgentBridge.from_spec({"key": SecretRef(name="k"), "members": [did_of(AGENT)], **extra})


def test_the_scheme_signs_a_fresh_binding_from_the_human_key() -> None:
    secrets = {"k": _pem(AGENT), "h": _openssh(HUMAN)}
    with bound_secrets(secrets):
        wire = _scheme(human_key=SecretRef(name="h")).seal(b"hi", TO, NOW)
        _, body, human = open_seal(wire, [did_of(AGENT)], "", NOW, SeenNonces())
        assert (body, human) == (b"hi", HUMAN_DID)
        assert open_seal(wire, [did_of(AGENT)], "", NOW + 299, SeenNonces())


def test_the_scheme_reads_an_encrypted_human_key_with_its_passphrase() -> None:
    pytest.importorskip("bcrypt")
    secrets = {"k": _pem(AGENT), "h": _openssh(HUMAN, b"pw"), "p": "pw", "bad": "no"}
    with bound_secrets(secrets):
        wire = _scheme(human_key=SecretRef(name="h"), human_key_passphrase=SecretRef(name="p")).seal(b"x", TO, NOW)
        assert open_seal(wire, [did_of(AGENT)], "", NOW, SeenNonces())[2] == HUMAN_DID
        for extra in ({}, {"human_key_passphrase": SecretRef(name="bad")}):
            with pytest.raises(IdentityError) as refused:
                _scheme(human_key=SecretRef(name="h"), **extra).seal(b"x", TO, NOW)
            assert "pw" not in str(refused.value) and "BEGIN" not in str(refused.value)


def test_a_given_binding_is_attached_as_it_is_and_wins_over_the_key() -> None:
    secrets = {"k": _pem(AGENT), "c": RUST_CERT.decode() + "\n", "h": _openssh(OTHER)}
    with bound_secrets(secrets):
        wire = _scheme(binding=SecretRef(name="c"), human_key=SecretRef(name="h")).seal(b"hi", TO, RUST_AT)
        assert open_seal(wire, [did_of(AGENT)], "", RUST_AT, SeenNonces())[2] == HUMAN_DID


def test_a_given_binding_must_name_this_agent_and_be_current() -> None:
    secrets = {"k": _pem(AGENT), "other": _cert(agent=OTHER).decode(), "old": _cert(not_after=1).decode(), "junk": "x"}
    with bound_secrets(secrets):
        for name in ("other", "old", "junk"):
            with pytest.raises(IdentityError) as refused:
                _scheme(binding=SecretRef(name=name)).seal(b"hi", TO, NOW)
            assert str(refused.value).endswith("binding")


def test_without_a_binding_the_seal_is_unchanged() -> None:
    with bound_secrets({"k": _pem(AGENT)}):
        wire = _scheme().seal(b"hi", TO, NOW)
    assert b"POLIS-AGENT-BINDING" not in wire
    assert open_seal(wire, [did_of(AGENT)], "", NOW, SeenNonces()) == (did_of(AGENT), b"hi", "")


def test_a_human_that_is_not_a_did_key_is_refused_at_build_time() -> None:
    with bound_secrets({"k": _pem(AGENT)}), pytest.raises(IdentityError):
        _scheme(humans=["did:web:example.com"])


def test_a_key_that_is_not_an_ed25519_openssh_key_is_refused() -> None:
    for bad in ("junk", _pem(HUMAN)):
        with pytest.raises(ValueError):
            load_human_key(bad)


def test_a_binding_that_outlives_the_limit_is_refused_and_one_at_the_limit_is_not() -> None:
    assert verify_binding(_cert(not_after=int(NOW) + BINDING_MAX_TTL), NOW)
    with pytest.raises(ValueError, match="outlives"):
        verify_binding(_cert(not_after=int(NOW) + BINDING_MAX_TTL + 1), NOW)


def test_a_binding_name_has_a_length_and_a_charset() -> None:
    for name in ("n" * 65, "a;b", "tab\t", "nul\0", "é"):
        with pytest.raises(ValueError):
            issue_binding(HUMAN, did_of(AGENT), name, NOT_AFTER)
    # a certificate signed by hand with such a name is refused on verification too
    lines = [HUMAN_DID, did_of(AGENT), "a;b", str(NOT_AFTER)]
    message = b"\0".join(part.encode() for part in (BINDING_MAGIC.decode(), *lines))
    cert = b"\n".join([BINDING_MAGIC, *(line.encode() for line in lines), b64(HUMAN.sign(message)).encode()])
    with pytest.raises(ValueError, match="bad name"):
        verify_binding(cert, NOW)
    assert issue_binding(HUMAN, did_of(AGENT), "mas lab-1.agent:x@y/z", NOT_AFTER)
