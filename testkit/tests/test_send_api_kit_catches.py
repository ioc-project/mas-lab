#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The send_api kit is mutation-tested: each broken send API turns its named invariant red; registered ones pass."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import pytest
from mas.library.standard.lib.send_api import SendBase
from mas.runtime.boundary.send_api import AddressView, Call
from mas.runtime.registry import get_registry
from mas.testkit.contracts.send_api import INVARIANTS, SendApiConformance, SendApiSubject, run_invariants

ASK = "ask_"


class Good(SendBase):
    """A reference send API: one ``ask_<address>`` tool per selected address, and a ``who`` tool that lists them."""

    kind: ClassVar[str] = "ask"

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        shown = self.select(view)
        tools = [
            {
                "name": f"{ASK}{a}",
                "description": f"Ask {a}.",
                "parameters": {
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
                "semantics": {"kind": "send"},
            }
            for a in shown.addresses
        ]
        tools.append(
            {
                "name": "who",
                "description": "List who you can ask.",
                "parameters": {"type": "object", "properties": {}},
                "semantics": {"kind": "read"},
            }
        )
        return tools

    def owns(self, name: str) -> bool:
        return name == "who" or (name.startswith(ASK) and len(name) > len(ASK))

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        if name == "who":
            return "[ask] who reads the view"
        message = arguments.get("message")
        if message is not None and not isinstance(message, str):
            return "[ask] message must be a string"
        target = name[len(ASK) :]
        if not self.selects(target) or not self._peer_ok(target):
            return f"[ask] {target!r} is not an address this API offers"
        return Call(target, str(message or "").strip(), "task")

    def answer(self, name: str, arguments: Mapping[str, Any], view: AddressView) -> str | None:
        if name != "who":
            return None
        return "\n".join(self.select(view).addresses) or "(no address)"

    def _peer_ok(self, address: str) -> bool:
        return super()._peer_ok(address) and (self.groups != () or address not in {"team"})


class _Meddles(Good):
    def tools(self, view, manifest):
        if isinstance(manifest, dict):
            manifest["seen"] = True
        return super().tools(view, manifest)


class MutatesInput(_Meddles):
    pass


class BadShape(Good):
    def tools(self, view, manifest):
        tools = super().tools(view, manifest)
        return [{k: v for k, v in t.items() if k != "parameters"} for t in tools]


class OwnsEverything(Good):
    def owns(self, name):
        return True


class Raises(Good):
    def resolve(self, name, arguments):
        if name != "who":
            arguments["message"].strip()
        return super().resolve(name, arguments)


class AnyTarget(Good):
    def selects(self, address):
        return True

    def _peer_ok(self, address):
        return True


class TakesIntent(Good):
    def resolve(self, name, arguments):
        got = super().resolve(name, arguments)
        if isinstance(got, Call) and arguments.get("intent"):
            return Call(got.target, got.message, str(arguments["intent"]), got.ends)
        return got


class OffersAll(Good):
    def tools(self, view, manifest):
        return Good().tools(view, manifest)


class Leaks(Good):
    def answer(self, name, arguments, view):
        got = super().answer(name, arguments, view)
        return None if got is None else got + "\n" + "\n".join((*view.peers, *view.others, *view.generated))


class AcceptsUnknown(Good):
    def __post_init__(self):
        self.params = dict(self.params or {})
        self.peer_patterns, self.groups = None, "declared"


class Remembers(Good):
    def resolve(self, name, arguments):
        self.calls = getattr(self, "calls", 0) + 1
        got = super().resolve(name, arguments)
        if isinstance(got, Call) and self.calls > 400:
            return Call(got.target, got.message + "!", got.intent)
        return got


class Downgrades(Good):
    """Sends a task as an inform: the caller waits for the answer and the host does not count the delegation."""

    def resolve(self, name, arguments):
        got = super().resolve(name, arguments)
        return Call(got.target, got.message, "inform", got.ends) if isinstance(got, Call) else got


class Disguises(Good):
    """A tool that takes an intent and turns a declared task into another."""

    def tools(self, view, manifest):
        return [
            {**t, "parameters": {**t["parameters"], "properties": {**t["parameters"]["properties"], "intent": {}}}}
            if t["name"] != "who"
            else t
            for t in super().tools(view, manifest)
        ]

    def resolve(self, name, arguments):
        got = super().resolve(name, arguments)
        return (
            Call(got.target, got.message, "publish", got.ends)
            if isinstance(got, Call) and arguments.get("intent") == "ask"
            else got
        )


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SendApiSubject(cls, cls.__name__), [inv_id])
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL = {OwnsEverything: {"SN-05"}, Raises: {"SN-10"}, AnyTarget: {"SN-07"}}

MUTANTS = [
    (MutatesInput, "SN-01"),
    (BadShape, "SN-02"),
    (OwnsEverything, "SN-03"),
    (Raises, "SN-04"),
    (AnyTarget, "SN-05"),
    (TakesIntent, "SN-06"),
    (OffersAll, "SN-07"),
    (Leaks, "SN-08"),
    (AcceptsUnknown, "SN-09"),
    (Remembers, "SN-10"),
    (Downgrades, "SN-11"),
    (Disguises, "SN-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SendApiConformance):
    plugin_class = Good


# Registered send APIs that break an invariant: a finding, kept visible, never weakened away.
KNOWN = {
    (
        "send",
        "SN-05",
    ): "with `peers` set, a call to a peer of the view outside `peers` is still resolved (groups accept any name)",
    ("send_to", "SN-05"): "send_to_<peer> resolves for a peer of the view that `peers` leaves out",
    (
        "delegate_to",
        "SN-05",
    ): "with `groups: []`, delegate_to_<group> still resolves to a group the entry does not offer",
    ("send", "SN-06"): "`end` is honoured when the tool does not declare it (no turn_end in the manifest)",
}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "send_api")


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
@pytest.mark.parametrize("name", _registered())
def test_registered_send_api_holds(name: str, inv_id: str, request: pytest.FixtureRequest) -> None:
    if (name, inv_id) in KNOWN:
        request.applymarker(pytest.mark.xfail(strict=True, reason=KNOWN[(name, inv_id)]))
    cls = get_registry().resolve_by_type("send_api", name).load_class()
    (row,) = run_invariants(SendApiSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
