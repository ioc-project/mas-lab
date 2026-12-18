#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract catalogue and the code say the same: every invariant of every kit is in a property, every property's
invariants exist, and every category of the registry is a kind with a contract or says why it has none."""

from __future__ import annotations

from mas.runtime.registry import get_registry
from mas.testkit import catalog, certify


def test_the_catalogue_equals_the_code() -> None:
    categories = {e["category"] for e in get_registry().list()}
    assert catalog.problems(categories) == []


def test_every_kind_of_the_catalogue_has_a_kit_and_the_other_way_round() -> None:
    assert set(certify.kinds()) == set(catalog.kinds())


def test_a_property_with_no_invariant_is_a_gap_with_a_reason() -> None:
    gaps = [p for k in catalog.kinds() for p in catalog.properties(k) if not p.get("invariants")]
    # every gap that is left names its reason (there may be none: every property is then checked)
    assert all((p.get("gap") or "").strip() for p in gaps)


def test_evaluate_guaranteed_violated_not_checked_and_gap() -> None:
    verdicts = {i: ("ok", "") for i in catalog.invariants_of("receive_api")}
    got = {p["id"]: p["state"] for p in catalog.evaluate("receive_api", verdicts)}
    assert {"total", "pure", "take_agrees", "render"} <= set(got)
    assert set(got.values()) == {"guaranteed"}
    unknown = {p["id"]: p["state"] for p in catalog.evaluate("checkpoint_store", {})}
    assert "guaranteed" not in unknown.values()  # a certificate with no verdict guarantees nothing
    verdicts["RC-04"] = ("fail", "takes a message twice")
    verdicts["RC-06"] = ("skip", "no hook")
    got = {p["id"]: p for p in catalog.evaluate("receive_api", verdicts)}
    assert got["take_agrees"]["state"] == "violated"
    assert "twice" in got["take_agrees"]["why"]
    assert got["render"]["state"] == "not_checked"
    assert got["total"]["state"] == "guaranteed"


def test_a_broken_catalogue_is_reported(monkeypatch) -> None:
    broken = {
        "kinds": {
            "receive_api": {
                **catalog.kinds()["receive_api"],
                "properties": [
                    {"id": "x", "class": "safety", "composes": True, "invariants": ["RC-99"], "statement": "s"}
                ],
            }
        },
        "spec_properties": [],
    }
    monkeypatch.setattr(catalog, "load", lambda: broken)
    found = catalog.problems()
    assert any("RC-99 does not exist" in f for f in found)
    assert any("RC-01 is in no property" in f for f in found)


def _every_property():
    for kind in catalog.kinds():
        yield from ((kind, p) for p in catalog.properties(kind))
    yield from (("spec", p) for p in catalog.load().get("spec_properties") or [])


def test_every_property_has_a_tier_and_a_severity_gaps_included() -> None:
    props = list(_every_property())
    assert props
    for kind, p in props:
        assert p["tier"] in catalog.TIERS, (kind, p["id"])
        assert p["severity"] in catalog.SEVERITIES, (kind, p["id"])


def test_the_labels_are_spread_not_flat() -> None:
    props = [p for _, p in _every_property()]
    for key, values in (("tier", catalog.TIERS), ("severity", catalog.SEVERITIES)):
        assert {p[key] for p in props} == set(values)


def test_a_missing_or_unknown_label_is_reported(monkeypatch) -> None:
    props = [
        {"id": "a", "class": "safety", "composes": True, "invariants": [], "gap": "g", "gap_kind": "open"},
        {
            "id": "b",
            "class": "safety",
            "tier": "nope",
            "severity": "huge",
            "composes": True,
            "invariants": [],
            "gap": "g",
        },
    ]
    broken = {"kinds": {"receive_api": {**catalog.kinds()["receive_api"], "properties": props}}, "spec_properties": []}
    monkeypatch.setattr(catalog, "load", lambda: broken)
    found = catalog.problems()
    assert any("receive_api.a: tier None" in f for f in found)
    assert any("receive_api.a: severity None" in f for f in found)
    assert any("receive_api.b: tier 'nope'" in f for f in found)
    assert any("receive_api.b: severity 'huge'" in f for f in found)


def test_evaluate_rows_carry_the_labels() -> None:
    rows = catalog.evaluate("receive_api", {})
    assert all(r["tier"] in catalog.TIERS and r["severity"] in catalog.SEVERITIES for r in rows)


PROPERTY_KEYS = {"id", "class", "tier", "severity", "composes", "invariants", "statement", "gap", "gap_kind"}


def test_no_property_has_an_unknown_key_or_a_null_one() -> None:
    """A flow-style ``statement:`` that is not quoted is cut at its first comma and the rest becomes a key with no
    value: the statement is lost and the catalogue still loads. Such a key, or any null value, is the sign."""
    bad = []
    for kind, entry in catalog.kinds().items():
        for prop in entry["properties"]:
            where = f"{kind}.{prop.get('id')}"
            bad += [f"{where}: unknown key {key!r}" for key in prop if key not in PROPERTY_KEYS]
            bad += [f"{where}: {key!r} is null" for key, value in prop.items() if value is None]
    assert bad == []


def test_an_invariant_outside_the_contract_is_not_a_failed_check_and_a_missing_one_is() -> None:
    # The certificate holds a row only for the invariants of the plugin's contract, and lists the others apart.
    verdicts = {i: ("ok", "") for i in catalog.invariants_of("receive_api") if i != "RC-06"}
    got = {p["id"]: p for p in catalog.evaluate("receive_api", verdicts, outside=["RC-06"])}
    assert got["render"]["state"] == "not_applicable"
    # An invariant with no row that nobody declared outside the contract is a check that did not run
    assert {p["id"]: p for p in catalog.evaluate("receive_api", verdicts)}["render"]["state"] == "not_checked"
    # A row that is there and skipped is a check that did not run
    verdicts["RC-06"] = ("skip", "the kit has no hook to give")
    assert {p["id"]: p for p in catalog.evaluate("receive_api", verdicts)}["render"]["state"] == "not_checked"


def test_run_all_leaves_out_what_is_not_applicable_and_reports_what_could_not_run() -> None:
    from mas.testkit.contracts.base import OUTSIDE_CONTRACT, NotApplicable, NotChecked, make_registry, run_all

    registry, invariant = make_registry()

    @invariant("X-01", "no feature")
    def _a(_s) -> None:
        raise NotApplicable("the plugin has no feature")

    @invariant("X-02", "kit limit")
    def _b(_s) -> None:
        raise NotChecked("the kit cannot build it")

    rows = {r[0]: r for r in run_all(registry, None)}
    assert "X-01" not in rows and OUTSIDE_CONTRACT == {"X-01": "the plugin has no feature"}
    assert rows["X-02"][2] == "skip"
