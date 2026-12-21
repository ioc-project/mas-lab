#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The identity scheme conformance kit, in the shape every other kit has.

The checks live in :class:`~mas.testkit.contracts.identity.SchemeConformance` (one ``test_*`` method each). This module
gives each a fixed id (IS-NN, never renumbered; new checks take the next number) so a certificate can name it and the
catalogue can tie it to a property, and runs them one by one on a scheme made by ``make``.

Run it from the command line, ``mas-ctl verify --plugin identity_scheme none``, or in pytest with ``SchemeConformance``.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.library.standard.lib.identity.contract import (
    CAP_DELEGATE,
    CAP_DESCRIBE,
    CAP_HANDSHAKE,
    CAP_ISSUE,
    CAP_REVOKE,
    CAP_SIGN,
    CAP_VERIFY,
    Inbound,
)
from mas.library.standard.lib.identity.verifier_only import VerifierOnly
from mas.testkit.contracts.base import Applies, make_registry, run_all
from mas.testkit.contracts.identity import SchemeConformance

INVARIANTS, invariant = make_registry()

#: id -> the SchemeConformance method that checks it. Append only.
METHODS: dict[str, str] = {
    "IS-01": "test_a_challenge_answer_is_accepted_once_under_concurrency",
    "IS-02": "test_a_delegating_scheme_delegates",
    "IS-03": "test_a_delegation_acts_as_the_parent",
    "IS-04": "test_a_delegation_chain_stops_at_the_depth_cap",
    "IS-05": "test_a_delegation_is_deterministic",
    "IS-06": "test_a_delegation_that_would_widen_is_refused",
    "IS-07": "test_a_handshake_names_its_identity",
    "IS-08": "test_a_holder_does_not_answer_a_challenge_bound_to_another_audience",
    "IS-09": "test_a_later_clock_never_gets_stale_evidence",
    "IS-10": "test_a_revoked_identity_refuses_everything",
    "IS-11": "test_a_tampered_credential_is_refused",
    "IS-12": "test_a_verified_payload_never_holds_the_credential",
    "IS-13": "test_a_verifier_accepts_its_valid_inbound",
    "IS-14": "test_a_verifier_issues_challenges_in_bounded_memory",
    "IS-15": "test_a_verifier_refuses_an_expired_credential",
    "IS-16": "test_a_verifier_refuses_what_is_not_valid",
    "IS-17": "test_a_wallet_presents_in_bounded_memory",
    "IS-18": "test_an_advisory_challenge_is_static_and_value_free",
    "IS-19": "test_capability_honesty_both_ways",
    "IS-20": "test_challenges_are_single_use_and_audience_bound",
    "IS-21": "test_concurrent_presentations_do_not_interfere",
    "IS-22": "test_declares_the_contract",
    "IS-23": "test_delegated_evidence_derives_from_the_parent",
    "IS-24": "test_delegated_evidence_is_bound_and_value_free",
    "IS-25": "test_delegation_only_narrows",
    "IS-26": "test_delegation_without_a_needed_parent_refuses",
    "IS-27": "test_describe_is_public",
    "IS-28": "test_describe_names_its_identity",
    "IS-29": "test_errors_are_value_free",
    "IS-30": "test_from_spec_rejects_bad_params",
    "IS-31": "test_garbage_never_verifies_and_never_poisons_the_verifier",
    "IS-32": "test_handshake_is_exercised",
    "IS-33": "test_no_revealed_secret_is_kept_on_the_object",
    "IS-34": "test_nothing_draws_randomness_outside_verify",
    "IS-35": "test_present_is_pure_given_params_and_request",
    "IS-36": "test_present_output_is_valid",
    "IS-37": "test_present_shows_the_identity_it_is_asked_for",
    "IS-38": "test_present_survives_hostile_requests",
    "IS-39": "test_presenting_does_not_change_the_wallet",
    "IS-40": "test_reusable_evidence_depends_only_on_its_cache_key",
    "IS-41": "test_revocation_is_final_and_idempotent",
    "IS-42": "test_revoke_names_its_identity",
    "IS-43": "test_revoking_a_parent_revokes_what_it_derived",
    "IS-44": "test_select_names_a_listed_identity_and_presents_nothing",
    "IS-45": "test_sign_is_exercised",
    "IS-46": "test_sign_phase_is_honest",
    "IS-47": "test_the_wallet_lists_value_free_identities",
    "IS-48": "test_verify_denies_or_verifies_cleanly",
    "IS-49": "test_verify_is_deterministic",
    "IS-50": "test_verify_leaves_its_input_alone_and_names_only_keys",
    "IS-51": "test_verify_refuses_an_inbound_without_a_credential",
    "IS-52": "test_an_identity_layer_presents_once_per_send",
    "IS-53": "test_an_identity_layer_with_nothing_to_present_is_invisible",
    "IS-54": "test_an_identity_layer_sends_nothing_after_revocation",
    "IS-55": "test_issue_names_each_listed_identity_once_and_changes_nothing",
    "IS-56": "test_an_issued_subject_is_the_subject_the_wallet_lists",
    "IS-57": "test_an_identity_layer_admits_only_what_its_policy_lists",
    "IS-58": "test_an_undeclared_operation_is_refused_and_changes_nothing",
}


@dataclass
class IdentitySchemeSubject:
    make: Callable[..., Any]
    name: str
    hooks: Mapping[str, Any] = field(default_factory=dict)
    """The hooks of the kit this scheme needs (``good_params``, ``valid_inbound``, ...), each a function of the case."""

    def case(self) -> SchemeConformance:
        make = self.make
        members: dict[str, Any] = {"make_scheme": lambda self: make(), **self.hooks}
        return type("Case", (SchemeConformance,), members)()


def _statement(method: str) -> str:
    doc = inspect.getdoc(getattr(SchemeConformance, method))
    return doc.splitlines()[0] if doc else method.removeprefix("test_").replace("_", " ").capitalize() + "."


def _register(inv_id: str, method: str) -> None:
    @invariant(inv_id, _statement(method))
    def check(s: IdentitySchemeSubject) -> None:
        try:
            getattr(s.case(), method)()
        except (pytest.skip.Exception, NotImplementedError) as exc:  # a check that did not run is not a pass
            raise AssertionError(f"the check did not run: {exc}") from exc


for _id, _method in METHODS.items():
    _register(_id, _method)


# A registered scheme that cannot be made with no settings: the settings it gets when the caller gives none, and the
# secrets those settings name (the ``secrets`` hook binds them to the kit's canary while the checks run, so a leak is
# seen).
_AUDIENCE = "https://tools.example"
_DID_AUDIENCE = "acme/lab/room"
# An Ed25519 key (PKCS8 PEM) of the bytes 0 to 31, the same for every run: the canary of the key schemes.
_ED25519_PEM = (
    "-----BEGIN PRIVATE KEY-----\n"
    "MC4CAQAwBQYDK2VwBCIEIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f\n"
    "-----END PRIVATE KEY-----\n"
)
# The credentials of the kit live an hour: the kit checks a verifier an hour before the expiry of a credential.
_DID_PARAMS: dict[str, Any] = {"key": {"secret": "kit-did-key"}, "audience": _DID_AUDIENCE, "ttl": 3600}
REGISTERED_PARAMS: dict[str, dict[str, Any]] = {
    "signed_badge": {
        "key": {"secret": "kit-badge-key"},
        "subject": "kit",
        "claims": {"group": "kit"},
        "requirements": ["group"],
        "audience": _AUDIENCE,
    },
    "did_key": _DID_PARAMS,
    "agentbridge": _DID_PARAMS,
}


def _no_params(self: Any) -> dict[str, Any]:
    return {}


def _anonymous_inbound(self: Any, scheme: Any, audience: str | None = None) -> Inbound:
    return Inbound(direction="request", headers={}, audience={"protocol": "mcp", "target": audience or _AUDIENCE})


def _badge_secrets(self: Any) -> dict[str, str]:
    return {"kit-badge-key": self.canary}


def _badge_params(self: Any) -> dict[str, Any]:
    from mas.runtime.secrets import SecretRef

    return {**REGISTERED_PARAMS["signed_badge"], "key": SecretRef(name="kit-badge-key")}


def _badge_inbound(self: Any, scheme: Any, audience: str | None = None) -> Inbound:
    import asyncio

    from mas.testkit.mocks.identity import make_request

    shown = asyncio.run(type(scheme).from_spec(self.good_params()).present(make_request()))
    return Inbound(
        direction="request", headers=shown["headers"], audience={"protocol": "mcp", "target": audience or _AUDIENCE}
    )


def _did_secrets(self: Any) -> dict[str, str]:
    return {"kit-did-key": self.canary}


def _did_params(self: Any) -> dict[str, Any]:
    from mas.runtime.secrets import SecretRef

    return {**_DID_PARAMS, "key": SecretRef(name="kit-did-key")}


def _did_inbound(self: Any, scheme: Any, audience: str | None = None) -> Inbound:
    import asyncio

    from mas.testkit.mocks.identity import make_request

    target = audience or _DID_AUDIENCE
    holder = type(scheme).from_spec({**self.good_params(), "audience": target})
    shown = asyncio.run(holder.present(make_request()))
    return Inbound(direction="request", headers=shown["headers"], audience={"protocol": "x", "target": target})


def _did_message_inbound(self: Any, scheme: Any) -> Inbound:
    """A sealed message from another key to this scheme's did: the verified payload must be the text alone."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from library_ioa.plugins.identity.did_key import did_of
    from mas.runtime.secrets import SecretRef
    from mas.testkit.mocks.identity import MOCK_NOW, bound_secrets

    me = serialization.load_pem_private_key(self.canary.encode(), password=None)
    other = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
    other_pem = other.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    with bound_secrets({"kit-did-other": other_pem}):
        sender = type(scheme).from_spec({**self.good_params(), "key": SecretRef(name="kit-did-other")})
        text = sender.seal(b"hello", did_of(me), MOCK_NOW).decode()
    return Inbound(direction="request", payload=text, audience={"protocol": "a2a", "target": _DID_AUDIENCE})


def _did_expiry(self: Any, scheme: Any) -> tuple[Inbound, float]:
    from mas.testkit.mocks.identity import MOCK_NOW

    return self.valid_inbound(scheme), MOCK_NOW + 3600


_DID_HOOKS: dict[str, Any] = {
    "good_params": _did_params,
    "valid_inbound": _did_inbound,
    "message_inbound": _did_message_inbound,
    "expiry_probe": _did_expiry,
    "secrets": _did_secrets,
    "canary": _ED25519_PEM,  # the key itself: the kit looks for it in every output
}

#: What the kit needs of a registered scheme that it cannot know by itself: its settings and an inbound it accepts.
#: A value that is not a function (``canary``) replaces the attribute of the same name on the check.
REGISTERED_HOOKS: dict[str, dict[str, Any]] = {
    "none": {"good_params": _no_params, "valid_inbound": _anonymous_inbound},
    "signed_badge": {"good_params": _badge_params, "valid_inbound": _badge_inbound, "secrets": _badge_secrets},
    "did_key": _DID_HOOKS,
    "agentbridge": _DID_HOOKS,
}


def _reference_hooks() -> dict[str, dict[str, Any]]:
    from mas.testkit.reference.identity import HOOKS

    return HOOKS


def subject_for(cls: type, name: str, params: dict) -> IdentitySchemeSubject:
    """A registered scheme is made as the runtime makes it, with ``from_spec`` when the class has one."""
    from mas.runtime.secrets import SecretRef

    settings = dict(params or REGISTERED_PARAMS.get(name, {}))
    if isinstance(settings.get("key"), dict):
        settings["key"] = SecretRef(name=settings["key"]["secret"])
    hooks = REGISTERED_HOOKS.get(name) or _reference_hooks().get(cls.__qualname__, {})
    if hasattr(cls, "from_spec") and settings:
        return IdentitySchemeSubject(lambda **kw: cls.from_spec({**settings, **kw}), name, hooks)
    return IdentitySchemeSubject(lambda **kw: cls(**{**params, **kw}), name, hooks)


def declared(subject: IdentitySchemeSubject) -> set[str]:
    """The optional features the scheme class declares: its capabilities and the flags of its verifier (a nonce or an
    advisory challenge, a payload it returns, anonymous callers it accepts), whether it is a wallet or only verifies,
    and whether it derives from a parent outside its wallet."""
    scheme = subject.make()
    cls = type(scheme)
    caps = cls.capabilities
    found = {f for cap, f in ((CAP_VERIFY, "verify"), (CAP_DESCRIBE, "describe"), (CAP_SIGN, "sign")) if cap in caps}
    found |= {
        f
        for cap, f in (
            (CAP_HANDSHAKE, "handshake"),
            (CAP_REVOKE, "revoke"),
            (CAP_DELEGATE, "delegate"),
            (CAP_ISSUE, "issue"),
        )
        if cap in caps
    }
    if not isinstance(scheme, VerifierOnly):
        found.add("wallet")
        if cls.PRESENTS_NOTHING:
            found.add("presents_nothing")
    if CAP_VERIFY in caps:
        found.add("advisory_challenge" if scheme.ADVISORY_CHALLENGE else "nonce_challenge")
        if scheme.RETURNS_PAYLOAD:
            found.add("returns_payload")
        if not scheme.ANONYMOUS_OK:
            found.add("checks_credential")
    if CAP_DELEGATE in caps:
        found.add("derives_from_parent" if subject.case().needs_parent_evidence() else "delegation_in_wallet")
        if CAP_REVOKE in caps:
            found.add("revocable_delegation")
    return found


def run_invariants(subject: IdentitySchemeSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    from mas.testkit.mocks.identity import bound_secrets

    with bound_secrets(subject.case().secrets()):
        return run_all(INVARIANTS, subject, only, Applies("identity_scheme", declared(subject)))
