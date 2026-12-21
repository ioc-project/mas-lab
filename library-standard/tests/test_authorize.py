#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Authorization: the policy table, the built-in providers, and the identity layer asking after the scheme verified.

Everything runs against fakes: a scripted scheme that verifies whom the test says, and a team source that is a function.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any, ClassVar

import pytest
from mas.library.standard.lib import authorize
from mas.library.standard.lib.authorize import AuthorizeError, Authorizer, Context, Decision
from mas.library.standard.lib.identity import holders, observe
from mas.library.standard.lib.identity.contract import IdentityError, Verified
from mas.library.standard.lib.stack import Envelope, Layer, PeerChallenge
from mas.library.standard.lib.stack.exchange import DIRECTION, OUT
from mas.library.standard.plugins.identity.layer import IdentityLayer, reset_shared
from mas.runtime.boundary.agentcomm.protocol import AgentCommError
from mas.testkit.mocks.scripted import MockScripted

ALICE, BOB, CAROL = "did:key:alice", "did:key:bob", "did:key:carol"
CANARY = "did:key:canary-subject"


def policy(provider: str = "static", **params: Any) -> dict[str, Any]:
    """The ``authorize`` a host gives a layer for a table of one policy ``p``."""
    return {"policy": "p", "policies": {"p": {"provider": provider, "params": params}}}


def table(**rows: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {"policy": next(iter(rows)), "policies": {k: {"provider": v[0], "params": v[1]} for k, v in rows.items()}}


def decide(
    authorize_spec: dict[str, Any], subject: str, claims: Mapping[str, Any] | None = None, **kw: Any
) -> Decision:
    return asyncio.run(authorize.build(authorize_spec, **kw).decide(subject, claims or {}))


# --- the providers ----------------------------------------------------------------------------------------------


def test_static_allows_a_listed_subject_and_denies_the_others() -> None:
    spec = policy(allow=[ALICE])
    assert decide(spec, ALICE) == Decision(True, "allowed")
    assert decide(spec, BOB) == Decision(False, "not_listed")


def test_an_empty_allow_list_allows_nobody_and_no_list_at_all_is_an_error() -> None:
    assert decide(policy(allow=[]), ALICE).allow is False
    with pytest.raises(AuthorizeError, match="allow, humans or both"):
        authorize.build(policy())


def test_static_humans_reads_the_verified_human_claim() -> None:
    spec = policy(humans=["did:key:ann"])
    assert decide(spec, BOB, {"human": "did:key:ann"}).allow is True
    assert decide(spec, BOB, {"human": "did:key:other"}) == Decision(False, "not_listed")
    assert decide(spec, BOB, {}) == Decision(False, "no_human")
    assert decide(spec, BOB, {"human": ["did:key:ann"]}).allow is False  # a claim that is not a string is no human
    assert decide(spec, "did:key:ann", {}).allow is False  # a subject is not a human


def test_static_with_both_keys_allows_either_and_the_subject_list_is_then_not_final() -> None:
    spec = policy(allow=[ALICE], humans=["did:key:ann"])
    assert decide(spec, ALICE).allow and decide(spec, BOB, {"human": "did:key:ann"}).allow
    assert not decide(spec, BOB).allow
    assert authorize.build(spec).subjects() is None  # a human can bring any subject
    assert authorize.build(policy(allow=[ALICE])).subjects() == {ALICE}


def test_any_authenticated_allows_every_verified_caller_and_lists_nobody() -> None:
    built = authorize.build(policy("any-authenticated"))
    assert asyncio.run(built.decide(CAROL, {})).allow and built.subjects() is None


def test_a_provider_param_it_does_not_read_is_refused() -> None:
    for provider, extra in (("static", {"allow": [], "alow": []}), ("any-authenticated", {"allow": []})):
        with pytest.raises(AuthorizeError, match="params"):
            authorize.build(policy(provider, **extra))


class Source:
    """A team source: a function from a team name to its members, that can be told to fail."""

    def __init__(self, **teams: Any) -> None:
        self.teams, self.reads = teams, 0

    def __call__(self, team: str) -> Any:
        self.reads += 1
        answer = self.teams[team]
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_team_reads_the_source_at_every_decision() -> None:
    source = Source(crew=[ALICE])
    spec = policy("team", team="crew", source="chat")
    built = authorize.build(spec, services={"chat": source})
    assert asyncio.run(built.decide(ALICE, {})).allow and not asyncio.run(built.decide(BOB, {})).allow
    source.teams["crew"].append(BOB)
    assert asyncio.run(built.decide(BOB, {})).allow
    assert source.reads == 3
    assert built.subjects() == {ALICE, BOB}


def test_team_can_match_the_human_claim_instead_of_the_subject() -> None:
    spec = policy("team", team="crew", source="chat", match="human")
    built = authorize.build(spec, services={"chat": Source(crew=["did:key:ann"])})
    assert asyncio.run(built.decide(BOB, {"human": "did:key:ann"})).allow
    assert asyncio.run(built.decide("did:key:ann", {})) == Decision(False, "no_human")
    assert built.subjects() is None


def test_a_team_source_that_fails_or_answers_wrongly_denies_and_lists_nobody() -> None:
    spec = policy("team", team="crew", source="chat")
    for answer in (OSError(CANARY), CANARY, [1, 2], None):
        built = authorize.build(spec, services={"chat": Source(crew=answer)})
        assert asyncio.run(built.decide(ALICE, {})) == Decision(False, "unavailable")
        assert built.subjects() == frozenset()


def test_a_team_whose_source_the_host_does_not_provide_is_an_error_naming_the_source() -> None:
    with pytest.raises(AuthorizeError, match="service 'chat' is not provided"):
        authorize.build(policy("team", team="crew", source="chat"))


def test_all_needs_every_policy_and_any_needs_one() -> None:
    rows = {
        "a": ("static", {"allow": [ALICE, BOB]}),
        "b": ("static", {"allow": [BOB, CAROL]}),
    }
    both = table(both=("all", {"policies": ["a", "b"]}), **rows)
    either = table(either=("any", {"policies": ["a", "b"]}), **rows)
    assert [decide(both, s).allow for s in (ALICE, BOB, CAROL)] == [False, True, False]
    assert [decide(either, s).allow for s in (ALICE, BOB, CAROL)] == [True, True, True]
    assert decide(both, ALICE).code == "not_listed" and decide(either, "did:key:x").code == "not_allowed"
    assert authorize.build(both).subjects() == {BOB}
    assert authorize.build(either).subjects() == {ALICE, BOB, CAROL}


def test_the_connect_set_of_a_combination_is_none_when_a_member_cannot_list() -> None:
    rows = {"a": ("static", {"allow": [ALICE]}), "h": ("static", {"humans": ["did:key:ann"]})}
    assert authorize.build(table(x=("any", {"policies": ["a", "h"]}), **rows)).subjects() is None
    assert authorize.build(table(x=("all", {"policies": ["a", "h"]}), **rows)).subjects() == {ALICE}


# --- the table -------------------------------------------------------------------------------------------------


def test_a_policy_that_names_nobody_declared_or_itself_is_an_error() -> None:
    with pytest.raises(AuthorizeError, match="policy 'p' is not declared"):
        authorize.build({"policy": "p", "policies": {}})
    with pytest.raises(AuthorizeError, match="policy 'nope' is not declared"):
        authorize.build(table(x=("all", {"policies": ["nope"]})))
    loop = table(a=("all", {"policies": ["b"]}), b=("any", {"policies": ["a"]}))
    with pytest.raises(AuthorizeError, match="names itself"):
        authorize.build(loop)


def test_an_unknown_provider_is_an_error() -> None:
    with pytest.raises(AuthorizeError, match="'ldap' is not an installed authorizer"):
        authorize.build(policy("ldap"))


def test_problems_lists_what_is_wrong_without_building_anything() -> None:
    rows = {
        "ok": {"provider": "static", "params": {"allow": []}},
        "bad": {"provider": "static", "params": {"allow": "x"}},
        "gone": {"provider": "ldap"},
        "ref": {"provider": "all", "params": {"policies": ["missing"]}},
        "a": {"provider": "all", "params": {"policies": ["b"]}},
        "b": {"provider": "all", "params": {"policies": ["a"]}},
        "c": {"provider": "all", "params": {"policies": ["a"]}},
    }
    found = authorize.problems(rows)
    assert any(p.startswith("policy 'bad': params") for p in found)
    assert "policy 'gone': provider 'ldap' is not an installed authorizer" in found
    assert "policy 'ref': names 'missing', which is not declared" in found
    assert {"policy 'a' names itself", "policy 'b' names itself"} <= set(found)
    assert not any("'ok'" in p or "'c' names" in p for p in found)  # one that only leans on a loop is not in it
    assert authorize.problems({"ok": rows["ok"]}) == []


def test_a_provider_can_be_given_by_the_caller_without_the_registry() -> None:
    class Never(Authorizer):
        provider: ClassVar[str] = "never"
        PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object", "additionalProperties": False}

        @classmethod
        def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Never:
            return cls()

        async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
            return Decision(False, "never")

    assert decide(policy("never"), ALICE, providers={"never": Never}) == Decision(False, "never")


# --- the identity layer ----------------------------------------------------------------------------------------


class OpenKey(MockScripted):
    """A scheme like ``did-key``: it proves a key and nothing more."""

    scheme: ClassVar[str] = "openkey"
    ADMITS_ANY_HOLDER: ClassVar[bool] = True


SCHEMES = {"scripted": MockScripted, "openkey": OpenKey}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    reset_shared()
    holders.reset()


@pytest.fixture()
def events(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(observe, "publish_record", seen.append)
    return seen


def serving(subject: str = ALICE, claims: Mapping[str, Any] | None = None, scheme: str = "openkey", **kw: Any):
    layer = IdentityLayer(identity="rec", scheme=scheme, params={}, schemes=SCHEMES, agent_id="desk", **kw)
    layer.caller.scheme._verified = Verified(subject=subject, claims=dict(claims or {}), source="signature")  # type: ignore[attr-defined]
    ran: list[Envelope] = []

    async def handler(envelope: Envelope) -> str:
        ran.append(envelope)
        return "handled"

    return layer, handler, ran


def call(layer: IdentityLayer, handler: Any) -> Any:
    return asyncio.run(layer.serve(handler)(Envelope(payload="hi", meta={"protocol": "a2a"})))


def authorized(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["kind"] == "identity.authorize"]


def test_an_authorized_caller_reaches_the_handler_and_the_decision_is_one_event(events: list[dict[str, Any]]) -> None:
    layer, handler, ran = serving(authorize=policy(allow=[ALICE]))
    assert call(layer, handler) == "handled" and len(ran) == 1
    (event,) = authorized(events)
    assert event["outcome"] == "ok" and event["code"] == "allowed" and event["policy"] == "p"
    assert (event["actor"], event["record"], event["scheme"], event["operation"]) == (
        "desk",
        "rec",
        "openkey",
        "message",
    )
    observe.validate_event(event)


def test_a_verified_caller_the_policy_does_not_list_is_refused_and_the_handler_never_runs(
    events: list[dict[str, Any]],
) -> None:
    layer, handler, ran = serving(BOB, authorize=policy(allow=[ALICE]))
    with pytest.raises(PeerChallenge) as refused:
        call(layer, handler)
    assert refused.value.code == "refused:not_authorized" and refused.value.challenge == {}
    assert ran == []
    verify, decision = [e for e in events if e["kind"] in {"identity.verify", "identity.authorize"}]
    assert verify["outcome"] == "ok"  # the scheme verified him: it is the policy that said no
    assert (decision["outcome"], decision["code"]) == ("denied", "not_listed")


def test_no_event_and_no_refusal_carries_a_subject_a_claim_or_a_team_member(events: list[dict[str, Any]]) -> None:
    layer, handler, _ = serving(CANARY, {"human": "did:key:human-canary"}, authorize=policy(allow=[ALICE]))
    with pytest.raises(PeerChallenge) as refused:
        call(layer, handler)
    assert "canary" not in repr(events) + str(refused.value) + repr(refused.value.__dict__)


def test_a_human_claim_policy_decides_on_the_verified_claim(events: list[dict[str, Any]]) -> None:
    spec = policy(humans=["did:key:ann"])
    layer, handler, ran = serving(BOB, {"human": "did:key:ann"}, authorize=spec)
    assert call(layer, handler) == "handled"
    reset_shared()
    layer, handler, ran = serving(BOB, {"did": BOB}, authorize=spec)
    with pytest.raises(PeerChallenge):
        call(layer, handler)
    assert ran == [] and [e["code"] for e in authorized(events)] == ["allowed", "no_human"]


def test_a_policy_that_fails_or_takes_too_long_refuses(events: list[dict[str, Any]]) -> None:
    def broken(team: str) -> Any:
        raise RuntimeError(CANARY)

    def slow(team: str) -> Any:
        time.sleep(0.5)
        return [ALICE]

    for spec, extra in (
        (policy("team", team="t", source="s"), {"services": {"s": broken}}),
        (policy("team", team="t", source="s"), {"services": {"s": slow}, "timeout": 0.05}),
    ):
        reset_shared()
        layer, handler, ran = serving(**extra, authorize=spec)
        with pytest.raises(PeerChallenge) as refused:
            call(layer, handler)
        assert refused.value.code == "refused:not_authorized" and ran == []
    assert [e["code"] for e in authorized(events)] == ["unavailable", "unavailable"]
    assert CANARY not in repr(events)


def test_a_provider_that_puts_a_value_in_its_code_is_cut_to_a_closed_word(
    events: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Leaky(Authorizer):
        provider: ClassVar[str] = "leaky"
        PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object"}

        @classmethod
        def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Leaky:
            return cls()

        async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
            return Decision(False, subject)

    monkeypatch.setattr(authorize, "lookup", lambda name, extra=None: Leaky)  # the layer reads the registry
    layer, handler, _ = serving(CANARY, authorize=policy("leaky"))
    with pytest.raises(PeerChallenge):
        call(layer, handler)
    assert authorized(events)[0]["code"] == "denied" and "canary" not in repr(events)


def test_a_scheme_that_admits_any_key_is_not_served_without_a_policy() -> None:
    layer, handler, ran = serving()
    with pytest.raises(AgentCommError, match="admits any holder of a valid key.*any-authenticated"):
        layer.serve(handler)
    assert ran == []


def test_any_authenticated_is_the_explicit_way_to_serve_anyone_with_a_key(events: list[dict[str, Any]]) -> None:
    layer, handler, _ = serving(CAROL, authorize=policy("any-authenticated"))
    assert call(layer, handler) == "handled"
    assert authorized(events)[0]["outcome"] == "ok"


def test_a_scheme_with_its_own_admission_is_served_as_before_and_decides_nothing_extra(
    events: list[dict[str, Any]],
) -> None:
    layer, handler, _ = serving(scheme="scripted")
    assert call(layer, handler) == "handled"
    assert authorized(events) == []


def test_a_policy_can_narrow_a_scheme_that_has_its_own_admission(events: list[dict[str, Any]]) -> None:
    layer, handler, ran = serving(BOB, scheme="scripted", authorize=policy(allow=[ALICE]))
    with pytest.raises(PeerChallenge):
        call(layer, handler)
    assert ran == []


def test_a_row_that_names_a_policy_the_table_lacks_stops_at_build_time() -> None:
    with pytest.raises(AgentCommError, match="authorize: policy 'p' is not declared"):
        IdentityLayer(identity="rec", scheme="openkey", params={}, schemes=SCHEMES, authorize={"policy": "p"})
    with pytest.raises(AgentCommError, match="authorize: policy 'p': params"):
        IdentityLayer(identity="rec", scheme="openkey", params={}, schemes=SCHEMES, authorize=policy(allow="x"))


def test_authorize_on_a_scheme_that_cannot_verify_is_refused() -> None:
    class Sender(MockScripted):
        scheme: ClassVar[str] = "sender"
        capabilities: ClassVar[frozenset[str]] = frozenset({"describe"})

    with pytest.raises(AgentCommError, match="authorize needs a scheme that verifies"):
        IdentityLayer(
            identity="rec", scheme="sender", params={}, schemes={"sender": Sender}, authorize=policy(allow=[ALICE])
        )


# --- a scheme's one-time state is kept only for a caller the policy accepted -------------------------------------


def committing(subject: str, spent: list[str], error: IdentityError | None = None) -> Any:
    def commit() -> None:
        spent.append(subject)
        if error is not None:
            raise error

    return commit


def test_the_scheme_commits_after_an_allow_and_never_after_a_denial() -> None:
    spent: list[str] = []
    layer, handler, ran = serving(authorize=policy(allow=[ALICE]))
    layer.caller.scheme._verified = Verified(  # type: ignore[attr-defined]
        subject=BOB, claims={}, source="signature", commit=committing(BOB, spent)
    )
    with pytest.raises(PeerChallenge, match="not_authorized"):
        call(layer, handler)
    assert spent == [] and ran == []  # a refused key leaves nothing behind
    layer.caller.scheme._verified = Verified(  # type: ignore[attr-defined]
        subject=ALICE, claims={}, source="signature", commit=committing(ALICE, spent)
    )
    assert call(layer, handler) == "handled"
    assert spent == [ALICE]


def test_a_commit_that_refuses_stops_the_call_with_its_code() -> None:
    spent: list[str] = []
    layer, handler, ran = serving(authorize=policy("any-authenticated"))
    layer.caller.scheme._verified = Verified(  # type: ignore[attr-defined]
        subject=ALICE,
        claims={},
        source="signature",
        commit=committing(ALICE, spent, IdentityError("refused", "bad_seal")),
    )
    with pytest.raises(PeerChallenge, match="refused:bad_seal"):
        call(layer, handler)
    assert spent == [ALICE] and ran == []


# --- authorize by name: issued subjects, built-in team sources, scheme lookup -----------------------------------------


def test_issued_allows_the_subjects_the_host_issued_and_shares_one_set() -> None:
    shared = authorize.SharedSubjects([ALICE, BOB])
    spec = policy("issued", subjects=shared)
    assert decide(spec, ALICE) == Decision(True, "allowed")
    assert decide(spec, CAROL) == Decision(False, "not_listed")
    assert shared.members() is shared.members()
    assert authorize.build(spec).subjects() == frozenset({ALICE, BOB})
    assert authorize.build(policy("issued", subjects=[ALICE])).subjects() == frozenset({ALICE})


def test_issued_without_issued_subjects_is_an_error_naming_the_host() -> None:
    with pytest.raises(AuthorizeError, match="no identities were issued"):
        authorize.build(policy("issued"))


def test_team_reads_a_registered_team_source_with_its_params() -> None:
    spec = policy("team", team="crew", source="inline", source_params={"teams": {"crew": [ALICE]}})
    assert decide(spec, ALICE).allow is True
    assert decide(spec, BOB).allow is False
    bad = policy("team", team="crew", source="inline", source_params={"teams": 3})
    with pytest.raises(AuthorizeError, match="team source 'inline'"):
        authorize.build(bad)
    assert authorize.lookup_team_source("no-such-source") is None
    from mas.library.standard.plugins.authorize.sources import InlineTeams

    assert authorize.lookup_team_source("inline") is InlineTeams
    assert InlineTeams.from_spec({"teams": {"t": ["a"]}}).members("t") == ["a"]
    assert InlineTeams({}).members("none") == []


def test_a_scheme_is_found_by_name_or_given_by_the_caller() -> None:
    from mas.library.standard.lib.identity.registry import lookup_scheme

    class Mine:
        pass

    assert lookup_scheme("mine", {"mine": Mine}) is Mine
    assert lookup_scheme("no-such-scheme-anywhere") is None
    assert lookup_scheme("none") is not None


# --- who may connect, and what a protocol carries ------------------------------------------------------------


def test_admission_follows_the_policy_of_the_layer() -> None:
    from mas.library.standard.lib.stack import admission_of

    listed, _, _ = serving(authorize=policy(allow=[ALICE]))
    admit = listed.admission()
    assert admit is not None and admit(ALICE) is True and admit(BOB) is False
    anyone, _, _ = serving(authorize=policy("any-authenticated"))
    assert anyone.admission()(BOB) is True  # type: ignore[misc]
    none, _, _ = serving()
    assert none.admission() is None
    assert admission_of([none]) is None and admission_of([]) is None
    both = admission_of([none, listed])
    assert both is not None and both(ALICE) is True and both(BOB) is False


def test_a_policy_that_cannot_list_its_subjects_admits_nobody() -> None:
    layer, _, _ = serving(authorize=policy(allow=[ALICE]))

    def boom() -> None:
        raise RuntimeError("down")

    layer._authorizer.subjects = boom  # type: ignore[union-attr, method-assign]
    assert layer.admission()(ALICE) is False  # type: ignore[misc]


def test_a_layer_carries_what_it_declares_else_what_is_below_it() -> None:
    from mas.library.standard.lib.stack import NO_CARRIER, Carrier
    from mas.library.standard.lib.stack.legacy import LinkLayer
    from mas.library.standard.plugins.identity.layer import _extensions_header
    from mas.testkit.mocks.layer import MockLower

    text = Carrier(protocol="p", text=True)

    class Declares(MockLower):
        CARRIER = text

    class Plain(Layer):
        needs_lower = True

    class Link:
        CARRIER = text

    assert MockLower().carrier is NO_CARRIER and Plain().carrier is NO_CARRIER
    above, below = Plain(), Declares()
    above.bind(below)
    assert above.carrier is text and above.admission() is None
    assert LinkLayer(Link()).carrier is text and LinkLayer(object()).carrier is NO_CARRIER
    headers: dict[str, str] = {}
    _extensions_header(headers, {"advertise": {"x": ["u"]}}, NO_CARRIER)  # type: ignore[typeddict-item]
    assert headers == {}


def test_a_message_this_side_sends_on_its_own_has_no_caller_to_verify(events: list[dict[str, Any]]) -> None:
    layer, handler, ran = serving(authorize=policy(allow=["nobody"]))
    sent = Envelope(payload=b"push", meta={DIRECTION: OUT})
    assert asyncio.run(layer.serve(handler)(sent)) == "handled" and len(ran) == 1
    assert authorized(events) == []
    assert not isinstance(call_denied(layer, handler), str)


def call_denied(layer: IdentityLayer, handler: Any) -> Any:
    """The same layer still refuses a request a caller sent."""
    try:
        return call(layer, handler)
    except PeerChallenge as refused:
        return refused
