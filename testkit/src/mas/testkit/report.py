#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The report of a check of one plugin: what failed, how much it matters, and what to run next.

``build`` turns the verdicts of a kit (``(id, statement, verdict, detail)`` rows) into one structure: the rating
(grade, score, coverage), the counts by severity, class and tier, and the violated properties, each with its severity,
class, tier, the invariants that failed (id, statement, message) and the plugin. ``render`` prints it as text; the
same structure is the JSON output. The short report names the flags that show more: ``--details`` adds every
invariant's message (skipped ones with their reason), ``--trace`` adds the trace of each failure.
"""

from __future__ import annotations

from typing import Any

from mas.testkit import catalog, rating
from mas.testkit.contracts import base

SEVERITIES = ("high", "medium", "low")
HINT_TRACE = "re-run with --trace for the failing trace"
HINT_DETAILS = "--details for every invariant's message"


def build(
    kind: str,
    plugin: str,
    rows: list[tuple[str, str, str, str]],
    *,
    traces: dict[str, str] | None = None,
    with_traces: bool = False,
) -> dict[str, Any]:
    """The report of ``plugin`` (a plugin of ``kind``) from the rows its kit gave."""
    traces = traces or {}
    verdicts = {i: (v, d) for i, _, v, d in rows}
    statements = {i: st for i, st, _, _ in rows}
    invariants = []
    for inv_id, statement, verdict, detail in rows:
        row: dict[str, Any] = {"id": inv_id, "statement": statement, "verdict": verdict, "detail": detail}
        if with_traces and inv_id in traces:
            row["trace"] = traces[inv_id]
        invariants.append(row)
    props = catalog.evaluate(kind, verdicts, base.OUTSIDE_CONTRACT) if kind in catalog.kinds() else []
    violations = []
    for prop in props:
        if prop["state"] != "violated":
            continue
        failed = [i for i in prop["invariants"] if verdicts.get(i, ("", ""))[0] in ("fail", "error")]
        violations.append(
            {
                "property": prop["id"],
                "severity": prop["severity"],
                "class": prop["class"],
                "tier": prop["tier"],
                "statement": prop["statement"],
                "plugin": f"{kind} {plugin}",
                "invariants": [
                    {
                        "id": i,
                        "statement": statements.get(i, ""),
                        "verdict": verdicts[i][0],
                        "detail": verdicts[i][1],
                        **({"trace": traces[i]} if with_traces and i in traces else {}),
                    }
                    for i in failed
                ],
            }
        )
    violations.sort(key=lambda v: (SEVERITIES.index(v["severity"]), v["class"], v["property"]))
    held = sum(r[2] == "ok" for r in rows)
    skipped = sum(r[2] == "skip" for r in rows)
    failed_n = sum(r[2] in ("fail", "error") for r in rows)
    rated = rating.rate(props) if props else None
    return {
        "kind": kind,
        "plugin": plugin,
        "ok": failed_n == 0,
        "invariants_total": len(rows),
        "invariants_held": held,
        "invariants_skipped": skipped,
        "invariants_failed": failed_n,
        "rating": rated,
        "violations": violations,
        "outside_contract": dict(sorted(base.OUTSIDE_CONTRACT.items())),
        "invariants": invariants,
        "hint": None if not failed_n or with_traces else HINT_TRACE,
    }


def _clip(text: str, width: int = 240) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def _trace_lines(trace: str | None, limit: int = 30) -> list[str]:
    lines = [_clip(line, 200) for line in (trace or "no trace kept").split("\n")]
    if len(lines) > limit:
        lines = [*lines[:limit], f"... {len(lines) - limit} more lines (--json has the whole trace)"]
    return [f"          | {line}" for line in lines]


def _row(label: str, share: dict) -> str:
    score = "n/a" if share["score"] is None else f"{share['score']}%"
    return (
        f"    {label:<14} score {score:>6}  {share['guaranteed']} guaranteed, {share['violated']} violated, "
        f"{share['not_checked']} not checked, {share['gap']} gaps"
    )


def render(data: dict[str, Any], *, details: bool = False, trace: bool = False) -> str:
    """The text of a report. Short by default; ``details`` and ``trace`` show more."""
    out = []
    r = data["rating"]
    head = f"{data['kind']} {data['plugin']}: " + ("holds" if data["ok"] else "FAILS")
    out.append(f"{head}{'' if r else ', no catalogue entry'}")
    out.append(
        f"  {data['invariants_held']}/{data['invariants_total']} invariants hold, "
        f"{data['invariants_skipped']} skipped, "
        f"{data['invariants_failed']} fail"
    )
    if r and r.get("properties"):
        for title, key, order in (
            ("by severity", "by_severity", SEVERITIES),
            ("by class", "by_class", None),
            ("by tier", "by_tier", catalog.TIERS),
        ):
            shares = r[key]
            out.append(f"  {title}:")
            for name in order or sorted(shares):
                if name in shares:
                    out.append(_row(name, shares[name]))
    if data["violations"]:
        out.append("  violated properties (most severe first):")
        for v in data["violations"]:
            ids = ", ".join(i["id"] for i in v["invariants"])
            out.append(
                f"    [{v['severity']}] {v['class']}/{v['tier']}  {v['property']}  ({ids})  plugin: {v['plugin']}"
            )
            out.append(f"        {v['statement']}")
            for inv in v["invariants"]:
                if details or trace:
                    out.append(f"        {inv['id']}: {_clip(inv['detail'])}")
                if trace:
                    out += _trace_lines(inv.get("trace"))
    elif not data["ok"]:
        out.append("  failed invariants (no property of the catalogue carries them):")
        for inv in data["invariants"]:
            if inv["verdict"] in ("fail", "error"):
                out.append(f"    {inv['id']}  {inv['statement']}")
                out.append(f"        {_clip(inv['detail'])}")
                if trace:
                    out += _trace_lines(inv.get("trace"))
    if details:
        out.append("  every invariant:")
        for inv in data["invariants"]:
            label = {"ok": "PASS", "skip": "SKIP"}.get(inv["verdict"], inv["verdict"].upper())
            out.append(f"    {label:5} {inv['id']}  {inv['statement']}")
            if inv["detail"] and inv["verdict"] in ("skip", "ok"):
                out.append(f"          {_clip(inv['detail'])}")
    if details and data["outside_contract"]:
        out.append("  outside this plugin's contract (it declares no such feature), so not checked:")
        for inv_id, why in data["outside_contract"].items():
            out.append(f"    {inv_id}  {_clip(why)}")
    if not data["ok"] and not trace:
        out.append(f"  {HINT_TRACE}" + ("" if details else f"; {HINT_DETAILS}"))
    return "\n".join(out)
