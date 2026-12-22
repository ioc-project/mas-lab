#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wallet's door offers ``issue`` and ``sign`` only to a scheme that declared them; a class with no ``USES`` keeps
what its contract allowed."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

import pytest
from mas.library.standard.lib.comm.delegation_api import class_link_uses, send_api_uses
from mas.library.standard.lib.identity.caller import Caller, IdentityApiNotDeclared
from mas.library.standard.lib.identity.contract import (
    CAP_ISSUE,
    CAP_SIGN,
    Evidence,
    IdentityInfo,
    IdentityScheme,
    PresentRequest,
)

FAR = 4102444800.0
REQ = PresentRequest(principal={"actor": "a"}, audience={"protocol": "mcp", "target": "http://127.0.0.1:9"}, task="t")


class _Plain(IdentityScheme):
    scheme: ClassVar[str] = "plain_wallet"
    capabilities: ClassVar[frozenset[str]] = frozenset()
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object"}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> _Plain:
        return cls()

    def identities(self) -> Sequence[IdentityInfo]:
        return [IdentityInfo(id="main", kind="agent", subject="", labels=[], status="active")]

    def select(self, req: PresentRequest) -> str | None:
        return "main"

    async def present(self, req: PresentRequest) -> Evidence:
        return Evidence(headers={"x": req.get("phase", "")}, valid_until=FAR, reusable=False)


class _Issuing(_Plain):
    scheme: ClassVar[str] = "issuing_wallet"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_ISSUE, CAP_SIGN})

    async def issue(self) -> Mapping[str, str]:
        return {"main": "did:example:main"}


async def test_a_scheme_that_declared_issue_lists_the_subjects_of_its_identities() -> None:
    assert await Caller("r", _Issuing()).issue() == {"main": "did:example:main"}


async def test_a_scheme_that_declared_sign_shows_what_it_signs_in_the_sign_phase() -> None:
    evidence = await Caller("r", _Issuing()).sign(REQ)
    assert evidence["headers"] == {"x": "sign"}


async def test_a_scheme_that_declared_neither_is_refused_with_the_typed_error() -> None:
    caller = Caller("r", _Plain())
    with pytest.raises(IdentityApiNotDeclared):
        await caller.api.identity.issue()
    with pytest.raises(IdentityApiNotDeclared):
        await caller.api.identity.sign(REQ)


def test_a_send_api_with_no_declaration_may_send_nothing() -> None:
    class Old:
        pass

    assert send_api_uses(Old()) == frozenset()
    assert class_link_uses(Old) == frozenset()
