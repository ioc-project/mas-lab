#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The classifier contract: a plugin reads a frozen copy of a span and answers a decision."""

from __future__ import annotations

import dataclasses

import pytest
from mas.runtime.contracts.transport_classifier import (
    Alias,
    AliasTable,
    Drop,
    Emit,
    Passthrough,
    SpanView,
    TransportClassifier,
)


class _Classifier:
    def scope_names(self) -> tuple[str, ...]:
        return ("scope",)

    def supported_sdk_range(self) -> str:
        return ">=1"

    def mapped_span_names(self) -> tuple[str, ...]:
        return ("call",)

    def classify_start(self, span: SpanView) -> Drop | Emit | Passthrough:
        return Emit({"kind": span.name}) if span.name == "call" else Passthrough()

    def classify_end(self, span: SpanView) -> Drop | Emit | Passthrough:
        return Drop()

    def aliases(self) -> AliasTable:
        return AliasTable({"call": Alias("sdk.call", {"a": "b"})})


def test_a_classifier_answers_a_decision_for_a_view_of_a_span() -> None:
    classifier = _Classifier()
    assert isinstance(classifier, TransportClassifier)
    assert classifier.classify_start(SpanView("call", "scope")) == Emit({"kind": "call"})
    assert classifier.classify_start(SpanView("other", "scope")) == Passthrough()
    assert classifier.classify_end(SpanView("call", "scope")) == Drop()
    assert classifier.aliases().events["call"] == Alias("sdk.call", {"a": "b"})


def test_a_view_of_a_span_is_a_frozen_copy() -> None:
    view = SpanView("call", "scope", attributes={"k": 1})
    with pytest.raises(dataclasses.FrozenInstanceError):
        view.name = "x"  # type: ignore[misc]
    assert view.span_id == "" and view.start_time_ns == 0 and AliasTable().events == {}
