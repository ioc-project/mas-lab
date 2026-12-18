#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The identity layer binding checks (IS-52 to IS-54, IS-57) catch a broken layer, and the sound schemes pass them."""

from __future__ import annotations

import pytest
from identity_kit_bases import Lean, Sound, make_kit
from mas.library.standard.plugins.identity.layer import IdentityLayer
from mas.testkit.mocks.identity import bound_secrets

CHECKS = {
    "IS-52": "test_an_identity_layer_presents_once_per_send",
    "IS-53": "test_an_identity_layer_with_nothing_to_present_is_invisible",
    "IS-54": "test_an_identity_layer_sends_nothing_after_revocation",
    "IS-57": "test_an_identity_layer_admits_only_what_its_policy_lists",
}


class Twice(IdentityLayer):
    """Asks the wallet again after it presented (a second presentation per send)."""

    async def _prepared(self, lower, envelope, *, refused):
        await super()._prepared(lower, envelope, refused=refused)
        return await super()._prepared(lower, envelope, refused=refused)


class AddsHeader(IdentityLayer):
    async def asend(self, envelope):
        return await super().asend(envelope.with_(headers={"x-id": "on"}))


class SendsAnyway(IdentityLayer):
    """Falls back to an unauthenticated send when the identity is refused."""

    async def asend(self, envelope):
        try:
            return await super().asend(envelope)
        except Exception:  # noqa: BLE001
            return await self._require().asend(envelope)


class AdmitsAnyone(IdentityLayer):
    """Admits every subject, whatever its policy lists."""

    def admission(self):
        return None if super().admission() is None else (lambda subject: True)


class NoHeaders(Lean):
    """An off identity: lists one identity and presents nothing."""

    PRESENTS_NOTHING = True

    async def present(self, req):
        from mas.library.standard.lib.identity.contract import Evidence

        return Evidence(valid_until=req["now"] + 60)


def _kit(scheme: type, layer: type | None):
    kit = make_kit(scheme)
    if layer is not None:
        kit.layer_class = lambda: layer  # type: ignore[method-assign]
    return kit


def _run(kit, check: str) -> None:
    with bound_secrets(kit.secrets()):
        getattr(kit, check)()


@pytest.mark.parametrize("scheme", [Lean, Sound], ids=lambda c: c.__name__)
def test_sound_layer_passes(scheme) -> None:
    kit = _kit(scheme, None)
    for check in CHECKS.values():
        try:
            _run(kit, check)
        except pytest.skip.Exception:
            pass


def test_the_off_check_runs_on_an_off_identity() -> None:
    _run(_kit(NoHeaders, None), CHECKS["IS-53"])


@pytest.mark.parametrize(
    ("scheme", "layer", "check", "why"),
    [
        (Lean, Twice, "IS-52", "asked to present"),
        (NoHeaders, AddsHeader, "IS-53", "added headers"),
        (Sound, SendsAnyway, "IS-54", "went through|left after"),
        (Sound, AdmitsAnyone, "IS-57", "admitted a subject"),
    ],
    ids=["twice", "adds-header", "sends-anyway", "admits-anyone"],
)
def test_a_broken_layer_turns_its_check_red(scheme, layer, check, why) -> None:
    with pytest.raises(AssertionError, match=why):
        _run(_kit(scheme, layer), CHECKS[check])


class ClaimsToPresentNothing(Lean):
    """Declares an off identity and presents a bearer all the same."""

    PRESENTS_NOTHING = True


def test_a_scheme_that_declares_an_off_identity_and_presents_something_is_red() -> None:
    with pytest.raises(AssertionError, match="declares PRESENTS_NOTHING and presents"):
        _run(_kit(ClaimsToPresentNothing, None), CHECKS["IS-53"])


def test_a_scheme_that_does_not_declare_an_off_identity_has_no_such_invariant() -> None:
    from mas.testkit.contracts.identity_scheme import IdentitySchemeSubject, run_invariants

    row = run_invariants(IdentitySchemeSubject(lambda **kw: Lean(), "lean"), ["IS-53"])
    assert row == []  # outside its contract: no row
