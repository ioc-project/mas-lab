#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The transport classifier kit is mutation-tested: each broken classifier turns its named invariant red."""

from __future__ import annotations

import pytest
from mas.runtime.registry import get_registry
from mas.runtime.schema.transport import INTERNAL, MESSAGE_RECEIVED, MESSAGE_SENT
from mas.runtime.transport.classifier import Alias, AliasTable, Drop, Emit, Passthrough
from mas.testkit.contracts.transport_classifier import (
    INVARIANTS,
    TransportClassifierConformance,
    TransportClassifierSubject,
    run_invariants,
)

SCOPE = "kit-sdk"


class Good:
    protocol = "kit"
    hooked_spans = ({"name": "kit.call", "attributes": {"mcp.method.name": "tools/call"}},)

    def scope_names(self):
        return (SCOPE,)

    def supported_sdk_range(self):
        return ">=1.0,<2"

    def mapped_span_names(self):
        return ("kit.send",)

    def aliases(self):
        return AliasTable(events={MESSAGE_SENT: Alias(event="kit.message.sent", attributes={"source": "source.agent"})})

    def classify_start(self, span):
        return Drop()

    def classify_end(self, span):
        if span.scope_name != SCOPE:
            return Passthrough()
        method = str(span.attributes.get("mcp.method.name") or "")
        if method == "tools/call":
            return Drop()
        return Emit(
            {
                "kind": INTERNAL,
                "protocol": "kit",
                "side": "server" if span.kind == "SERVER" else "client",
                "correlation_key": span.span_id or "none",
                "attributes": {"span_name": span.name, "method": method},
            }
        )


class Raises(Good):
    def classify_end(self, span):
        return super().classify_end(span) if span.attributes.get("mcp.method.name", "") is not None else Drop().x


class NotADecision(Good):
    def classify_start(self, span):
        return None


class Counts(Good):
    n = 0

    def classify_end(self, span):
        type(self).n += 1
        return Drop() if self.n % 2 else super().classify_end(span)


class Writes(Good):
    def classify_end(self, span):
        span.attributes["seen"] = True
        return super().classify_end(span)


class BadKind(Good):
    def classify_end(self, span):
        got = super().classify_end(span)
        return Emit({**got.event_fields, "kind": "transport.bogus"}) if isinstance(got, Emit) else got


class OtherProtocol(Good):
    def classify_end(self, span):
        got = super().classify_end(span)
        return Emit({**got.event_fields, "protocol": "other"}) if isinstance(got, Emit) else got


class Twice(Good):
    def classify_start(self, span):
        return self.classify_end(span)


class BadRange(Good):
    def supported_sdk_range(self):
        return "latest"


class ListScopes(Good):
    def scope_names(self):
        return [SCOPE]


class Claims(Good):
    def classify_end(self, span):
        got = super().classify_end(span)
        return (
            Emit({"kind": INTERNAL, "protocol": "kit", "side": "client", "correlation_key": "x"})
            if isinstance(got, Passthrough)
            else got
        )


class DeadAlias(Good):
    def aliases(self):
        return AliasTable(events={MESSAGE_SENT: Alias(event="kit.message.sent", attributes={"agent_id": "agent.name"})})


class MergedNames(Good):
    def aliases(self):
        attrs = {"source": "source.agent", "target": "source.agent"}
        return AliasTable(events={MESSAGE_SENT: Alias(event="kit.message.sent", attributes=attrs)})


class OtherNamespace(Good):
    def aliases(self):
        return AliasTable(events={MESSAGE_SENT: Alias(event="a2a.message.sent", attributes={"source": "source.agent"})})


class SameEventTwice(Good):
    def aliases(self):
        return AliasTable(
            events={
                MESSAGE_SENT: Alias(event="kit.message", attributes={"source": "source.agent"}),
                MESSAGE_RECEIVED: Alias(event="kit.message", attributes={"source": "source.agent"}),
            }
        )


class ForgetsMapped(Good):
    """Claims a span name and answers it as an unknown span."""

    def classify_end(self, span):
        return Passthrough() if span.name == "kit.send" else super().classify_end(span)


class DoublesHooked(Good):
    """Emits an event for a call the hooks already report."""

    def classify_end(self, span):
        got = super().classify_end(span)
        if isinstance(got, Drop):
            return Emit({"kind": INTERNAL, "protocol": "kit", "side": "client", "correlation_key": span.span_id or "x"})
        return got


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(TransportClassifierSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Raises, "TC-01"),
    (NotADecision, "TC-01"),
    (Counts, "TC-02"),
    (Writes, "TC-02"),
    (BadKind, "TC-03"),
    (OtherProtocol, "TC-03"),
    (Twice, "TC-04"),
    (BadRange, "TC-05"),
    (ListScopes, "TC-05"),
    (Claims, "TC-06"),
    (DeadAlias, "TC-07"),
    (MergedNames, "TC-07"),
    (OtherNamespace, "TC-07"),
    (SameEventTwice, "TC-07"),
    (ForgetsMapped, "TC-08"),
    (DoublesHooked, "TC-09"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(TransportClassifierConformance):
    plugin_class = Good


FINDINGS = {
    ("mcp", "TC-06"): (
        "MCPTransportClassifier emits a transport.session event for an 'initialize' span before it checks the scope: "
        "a span of another library is claimed (intake routes by scope, so it does not reach it today)"
    ),
    ("mcp", "TC-07"): (
        "the MCP discovery alias renames the attribute agent_id, but the hook lifts agent_id into the event's own "
        "field before it builds the event, so the rename never applies (agent.name comes from the event field)"
    ),
}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "transport_classifier")


def _cases():
    for name in _registered():
        for inv_id in INVARIANTS:
            mark = [pytest.mark.xfail(strict=True, reason=FINDINGS[name, inv_id])] if (name, inv_id) in FINDINGS else []
            yield pytest.param(name, inv_id, marks=mark, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_cases()))
def test_registered_classifier_holds(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("transport_classifier", name).load_class()
    (row,) = run_invariants(TransportClassifierSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id} {row[2]}: {row[3]}"
