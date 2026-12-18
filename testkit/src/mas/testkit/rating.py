#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A reliability rating from evaluated catalogue properties (see docs/references/verify.md, "Rating").

The rating measures the checks that exist, not absolute reliability. A property counts as passed only when a valid
certificate says its invariants hold; a property nothing checks (a gap) or whose check was skipped is never passed.

* weight of a property: high 5, medium 3, low 1;
* ``score``: weight of the guaranteed properties over the weight of every property that applies (a property none of
  whose invariants is in the plugin's contract, and a gap of kind ``not_applicable``, do not apply), as a percentage;
* ``coverage``: weight of the properties that were checked (guaranteed or violated) over the same total;
* ``checked_score``: weight guaranteed over weight checked, for the reader who wants quality apart from coverage;
* ``grade``: A at 90 or more, B at 75, C at 60, D at 40, E below; a violated high-severity property caps it at D
  whatever the share;
* per class (security, safety, ...), per tier and per severity: the same score and coverage over the subset.

A spec is rated by its weakest link: per class the lowest class score of the plugins that have the class, and the
list of plugins that drag it down.
"""

from __future__ import annotations

from typing import Any

WEIGHTS = {"high": 5, "medium": 3, "low": 1}
GRADES = (("A", 90.0), ("B", 75.0), ("C", 60.0), ("D", 40.0))
ORDER = "ABCDE"
CAP = "D"
STATES = ("guaranteed", "violated", "not_checked", "gap")  # the states of a property that counts in the score
DRAG_BELOW = 90.0  # a plugin drags a class down when its score for it is under an A


def weight(prop: dict) -> int:
    return WEIGHTS.get(prop.get("severity"), WEIGHTS["medium"])


def applies(prop: dict) -> bool:
    """Whether the property is part of this plugin's contract: not one about a feature it does not have."""
    return prop["state"] != "not_applicable" and not (
        prop["state"] == "gap" and prop.get("gap_kind") == "not_applicable"
    )


def grade_of(score: float) -> str:
    for letter, floor in GRADES:
        if score >= floor:
            return letter
    return "E"


def worse(a: str, b: str) -> str:
    return max(a, b, key=ORDER.index)


def _share(props: list[dict]) -> dict[str, Any]:
    live = [p for p in props if applies(p)]
    total = sum(weight(p) for p in live)
    good = sum(weight(p) for p in live if p["state"] == "guaranteed")
    checked = sum(weight(p) for p in live if p["state"] in ("guaranteed", "violated"))
    return {
        "score": round(100.0 * good / total, 1) if total else None,
        "coverage": round(100.0 * checked / total, 1) if total else None,
        "checked_score": round(100.0 * good / checked, 1) if checked else None,
        "properties": len(live),
        **{s: sum(p["state"] == s for p in live) for s in STATES},
        "not_applicable": sum(p["state"] == "not_applicable" for p in props),
    }


def _by(props: list[dict], key: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for value in sorted({p.get(key, "?") for p in props}):
        out[value] = _share([p for p in props if p.get(key, "?") == value])
    return out


def rate(props: list[dict]) -> dict[str, Any]:
    """The rating of one plugin from its evaluated properties (``catalog.evaluate`` rows)."""
    whole = _share(props)
    violated_high = [p["id"] for p in props if p["state"] == "violated" and p.get("severity") == "high"]
    if whole["score"] is None:
        return {
            **whole,
            "grade": None,
            "capped": False,
            "violated_high": [],
            "by_class": {},
            "by_tier": {},
            "by_severity": {},
        }
    letter = grade_of(whole["score"])
    capped = bool(violated_high) and ORDER.index(letter) < ORDER.index(CAP)
    if violated_high:
        letter = worse(letter, CAP)
    return {
        **whole,
        "grade": letter,
        "capped": capped,
        "violated_high": violated_high,
        "by_class": _by(props, "class"),
        "by_tier": _by(props, "tier"),
        "by_severity": _by(props, "severity"),
    }


def summary(props: list[dict]) -> dict[str, dict]:
    """Counts of properties by severity and by tier, each by state: what a certificate carries."""
    out: dict[str, dict] = {}
    for key in ("severity", "tier"):
        out[f"by_{key}"] = {
            value: {s: sum(p["state"] == s for p in props if p.get(key) == value) for s in (*STATES, "not_applicable")}
            for value in sorted({p.get(key) for p in props if p.get(key)})
        }
    return out


def rate_spec(plugins: list[dict]) -> dict[str, Any]:
    """The weakest link of a spec. ``plugins`` are the entries ``verify.check_plugin`` gives (those with
    ``properties``). Per class: the lowest class score and the plugins that drag it down; the grade is the worst
    grade of a plugin."""
    rated = []
    for p in plugins:
        if p.get("properties"):
            r = p.get("rating") or rate(p["properties"])
            if r["grade"]:
                rated.append((f"{p['kind']} {p.get('name') or p.get('ref')}", r))
    if not rated:
        return {"grade": None, "weakest": None, "by_class": {}, "drag": []}
    classes = sorted({c for _, r in rated for c in r["by_class"]})
    by_class: dict[str, Any] = {}
    for c in classes:
        scored = [
            (who, r["by_class"][c]["score"]) for who, r in rated if r["by_class"].get(c, {}).get("score") is not None
        ]
        if not scored:
            continue
        who, low = min(scored, key=lambda t: t[1])
        by_class[c] = {
            "score": low,
            "weakest": who,
            "drag": [w for w, s in sorted(scored, key=lambda t: t[1]) if s < DRAG_BELOW],
        }
    grade = "A"
    for _, r in rated:
        grade = worse(grade, r["grade"])
    weakest = min(rated, key=lambda t: (-ORDER.index(t[1]["grade"]), t[1]["score"] or 0))
    return {
        "grade": grade,
        "weakest": weakest[0],
        "by_class": by_class,
        "drag": [who for who, r in rated if r["grade"] not in ("A", "B")],
    }


def line(rating: dict) -> str:
    """One line: grade, score, coverage, what capped it."""
    if not rating.get("grade"):
        return "unrated"
    cap = f", capped by violated high: {', '.join(rating['violated_high'])}" if rating.get("capped") else ""
    return f"grade {rating['grade']} (score {rating['score']}%, coverage {rating['coverage']}%{cap})"
