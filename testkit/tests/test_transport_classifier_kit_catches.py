#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The transport classifier kit is mutation-tested: each broken classifier turns its named invariant red."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.runtime.contracts.transport_classifier import Alias, AliasTable, Drop, Emit, Passthrough
from mas.runtime.registry import get_registry
from mas.runtime.schema.transport import INTERNAL, MESSAGE_RECEIVED, MESSAGE_SENT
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


class EmitsNothing(Good):
    """Declares an SDK scope and never emits for a span of it."""

    def classify_end(self, span):
        return Drop() if span.scope_name == SCOPE else super().classify_end(span)


class MapsWithoutScope(Good):
    """Declares span names to see and no scope to see them in."""

    def scope_names(self):
        return ()


class FromHooksOnly(Good):
    """Owns no scope and maps nothing: its events come from the hooks."""

    hooked_spans = ()

    def scope_names(self):
        return ()

    def mapped_span_names(self):
        return ()

    def aliases(self):
        return AliasTable()

    def classify_end(self, span):
        return Passthrough()


def verdict(cls: type, inv_id: str) -> str:
    row = one_row(run_invariants(TransportClassifierSubject(cls, cls.__name__), [inv_id]))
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
    (EmitsNothing, "TC-03"),
    (MapsWithoutScope, "TC-08"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_classifier_that_declares_nothing_optional_is_not_held_to_it() -> None:
    # kills: invariants of an undeclared feature being run, or listed as skipped
    rows = run_invariants(TransportClassifierSubject(FromHooksOnly, "FromHooksOnly"))
    assert {r[0] for r in rows} == set(INVARIANTS) - {"TC-03", "TC-07", "TC-08", "TC-09"}
    assert {r[2] for r in rows} == {"ok"}, rows


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(TransportClassifierConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "transport_classifier")
