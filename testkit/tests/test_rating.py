#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The reliability rating: weights, the cap of a violated high property, coverage kept apart, the weakest link."""

from __future__ import annotations

from mas.testkit import catalog, certify, rating


def prop(pid, state, severity="medium", cls="safety", tier="contract", **extra):
    return {"id": pid, "state": state, "severity": severity, "class": cls, "tier": tier, **extra}


def test_weighted_score_and_coverage_are_kept_apart() -> None:
    props = [prop("a", "guaranteed", "high"), prop("b", "guaranteed", "low"), prop("c", "gap", "medium")]
    r = rating.rate(props)
    assert r["score"] == round(100 * 6 / 9, 1)  # 5 + 1 guaranteed of 5 + 1 + 3
    assert r["coverage"] == round(100 * 6 / 9, 1)
    assert r["checked_score"] == 100.0
    assert r["gap"] == 1


def test_unchecked_is_never_counted_as_passed() -> None:
    r = rating.rate([prop("a", "not_checked", "high"), prop("b", "gap", "high")])
    assert r["score"] == 0.0 and r["coverage"] == 0.0 and r["checked_score"] is None
    assert r["grade"] == "E"


def test_a_property_that_cannot_apply_is_left_out() -> None:
    r = rating.rate([prop("a", "guaranteed"), prop("b", "gap", gap_kind="not_applicable")])
    assert r["score"] == 100.0 and r["properties"] == 1 and r["grade"] == "A"


def test_a_violated_high_property_caps_the_grade_at_d() -> None:
    props = [prop(f"p{i}", "guaranteed", "high") for i in range(40)] + [prop("bad", "violated", "high")]
    r = rating.rate(props)
    assert r["score"] > 95 and r["grade"] == "D" and r["capped"] and r["violated_high"] == ["bad"]
    medium = [prop(f"p{i}", "guaranteed", "high") for i in range(40)] + [prop("bad", "violated", "medium")]
    assert rating.rate(medium)["grade"] == "A"


def test_a_low_score_with_a_violated_high_stays_below_d() -> None:
    r = rating.rate([prop("bad", "violated", "high")])
    assert r["grade"] == "E" and not r["capped"]


def test_grade_thresholds() -> None:
    assert [rating.grade_of(s) for s in (100, 90, 89.9, 75, 60, 40, 39.9)] == ["A", "A", "B", "B", "C", "D", "E"]


def test_per_class_subscores() -> None:
    props = [
        prop("s1", "guaranteed", "high", cls="security"),
        prop("s2", "guaranteed", "high", cls="security"),
        prop("m1", "violated", "medium", cls="mealy"),
        prop("m2", "guaranteed", "medium", cls="mealy"),
    ]
    r = rating.rate(props)
    assert r["by_class"]["security"]["score"] == 100.0
    assert r["by_class"]["mealy"]["score"] == 50.0
    assert r["by_severity"]["high"]["score"] == 100.0


def test_spec_weakest_link_per_class_and_the_plugins_that_drag() -> None:
    good = {"kind": "codec", "name": "a", "ref": None, "properties": [prop("x", "guaranteed", cls="security")]}
    weak = {
        "kind": "memory",
        "name": "b",
        "ref": None,
        "properties": [prop("y", "guaranteed", cls="security"), prop("z", "violated", "high", cls="security")],
    }
    out = rating.rate_spec([good, weak, {"kind": "x", "name": "n", "ref": None}])
    assert out["by_class"]["security"] == {"score": 37.5, "weakest": "memory b", "drag": ["memory b"]}
    assert out["grade"] == "E" and out["weakest"] == "memory b" and out["drag"] == ["memory b"]
    assert rating.rate_spec([])["grade"] is None


def test_the_catalogue_rates_a_certificate_of_all_ok() -> None:
    verdicts = {i: ("ok", "") for i in catalog.invariants_of("secret_store")}
    r = rating.rate(catalog.evaluate("secret_store", verdicts))
    assert r["coverage"] is not None and r["violated"] == 0
    assert r["grade"] in "ABCDE"


def test_summary_counts_by_severity_and_tier() -> None:
    s = rating.summary([prop("a", "guaranteed", "high", tier="sanity"), prop("b", "gap", "high", tier="sanity")])
    assert s["by_severity"]["high"]["guaranteed"] == 1 and s["by_severity"]["high"]["gap"] == 1
    assert s["by_tier"]["sanity"]["gap"] == 1


def test_a_certificate_carries_the_summary(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MAS_CERTIFICATES_DIR", str(tmp_path))
    cert = certify.issue("secret_store", "env")
    assert set(cert["properties"]) == {"by_severity", "by_tier"}
    assert sum(sum(v.values()) for v in cert["properties"]["by_severity"].values()) == len(
        catalog.properties("secret_store")
    )
    rows = certify.listing()
    assert rows and "grade" not in rows[0] and rows[0]["holds"] is True


def test_a_property_that_is_not_applicable_to_the_plugin_is_left_out_of_its_score() -> None:
    r = rating.rate([prop("a", "guaranteed"), prop("b", "not_applicable"), prop("c", "not_checked")])
    assert r["properties"] == 2 and r["not_applicable"] == 1
    assert r["score"] == 50.0  # b is not a failed check; c still is
