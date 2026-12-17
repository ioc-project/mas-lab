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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all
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
}


@dataclass
class IdentitySchemeSubject:
    make: Callable[..., Any]
    name: str


def _statement(method: str) -> str:
    doc = inspect.getdoc(getattr(SchemeConformance, method))
    return doc.splitlines()[0] if doc else method.removeprefix("test_").replace("_", " ").capitalize() + "."


def _register(inv_id: str, method: str) -> None:
    @invariant(inv_id, _statement(method))
    def check(s: IdentitySchemeSubject) -> None:
        class Case(SchemeConformance):
            def make_scheme(self):
                return s.make()

        try:
            getattr(Case(), method)()
        except pytest.skip.Exception as exc:
            raise NotChecked(str(exc)) from exc
        except NotImplementedError as exc:
            raise NotChecked(str(exc)) from exc
        except AssertionError as exc:
            if "implement " in str(exc):  # a hook the scheme's subject does not give: not checked, not failed
                raise NotChecked(str(exc)) from exc
            raise


for _id, _method in METHODS.items():
    _register(_id, _method)


# A registered scheme that cannot be made with no settings: the settings it gets when the caller gives none, and the
# secrets those settings name (bound while the checks run).
REGISTERED_PARAMS: dict[str, dict[str, Any]] = {
    "signed_badge": {"key": {"secret": "kit-badge-key"}, "subject": "kit"},
    "did_key": {"key": {"secret": "kit-did-key"}, "audience": "kit"},
    "agentbridge": {"key": {"secret": "kit-did-key"}, "audience": "kit"},
}
# An Ed25519 key (PKCS8 PEM) of the bytes 0 to 31, the same for every run.
_ED25519_PEM = (
    "-----BEGIN PRIVATE KEY-----\n"
    "MC4CAQAwBQYDK2VwBCIEIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f\n"
    "-----END PRIVATE KEY-----\n"
)
REGISTERED_SECRETS: dict[str, dict[str, str]] = {
    "signed_badge": {"kit-badge-key": "kit-badge-signing-key-0123456789"},
    "did_key": {"kit-did-key": _ED25519_PEM},
    "agentbridge": {"kit-did-key": _ED25519_PEM},
}


def subject_for(cls: type, name: str, params: dict) -> IdentitySchemeSubject:
    """A registered scheme is made as the runtime makes it, with ``from_spec`` when the class has one."""
    from mas.runtime.secrets import SecretRef

    settings = dict(params or REGISTERED_PARAMS.get(name, {}))
    if isinstance(settings.get("key"), dict):
        settings["key"] = SecretRef(name=settings["key"]["secret"])
    if hasattr(cls, "from_spec") and settings:
        return IdentitySchemeSubject(lambda **kw: cls.from_spec({**settings, **kw}), name)
    return IdentitySchemeSubject(lambda **kw: cls(**{**params, **kw}), name)


def run_invariants(subject: IdentitySchemeSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    from mas.testkit.mocks.identity import bound_secrets

    with bound_secrets(REGISTERED_SECRETS.get(subject.name, {})):
        return run_all(INVARIANTS, subject, only)
