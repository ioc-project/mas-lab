# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Sessions that share one converter stay apart: converting them together gives what converting each alone gives.

The ids the runtime makes for an execution (``<agent>-<turn>-exec``) are the same in every session, so two sessions in
one stream repeat them. The session id is what tells them apart (docs/references/ids.md).
"""

import json
from collections import Counter
from pathlib import Path

import pytest
from mas.library.telemetry.conversion import replay_events_file

REAL_RUN = Path(__file__).resolve().parents[4] / "library-samples/apps/trip-planner/traces/events.jsonl"
ID_FIELDS = ("call_id", "parent_call_id", "llm_call_id", "part_id")


def session_of(rows, session):
    """One real run, as the given session: every record names it; ids made per call stay unique, ``*-exec`` repeat."""
    out = []
    for row in rows:
        row = {**row, "session_id": session}
        for name in ID_FIELDS:
            value = row.get(name)
            if isinstance(value, str) and value and not value.endswith("-exec"):
                row[name] = f"{value}@{session}"
        out.append(row)
    return out


def interleave(*streams):
    longest = max(map(len, streams))
    return [stream[i] for i in range(longest) for stream in streams if i < len(stream)]


def convert(tmp_path, rows, profile):
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "events.jsonl"
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    out = tmp_path / "spans.jsonl"
    replay_events_file(source, out, app_name="example", converter_profile=profile)
    spans = [json.loads(line) for line in out.read_text().splitlines()]
    call_of = {s["context"]["span_id"]: s["attributes"].get("mas.call.id", "") for s in spans}
    return Counter(
        (
            s["name"],
            s["attributes"].get("mas.agent.id", ""),
            s["attributes"].get("mas.call.id", ""),
            call_of.get(s.get("parent_id"), ""),
        )
        for s in spans
        if s["name"] not in ("root", "example.graph")
    )


@pytest.mark.skipif(not REAL_RUN.exists(), reason="the real trip-planner trace is not in this checkout")
@pytest.mark.parametrize("profile", ["raw", "observe_sdk"])
def test_two_sessions_in_one_stream_convert_as_each_alone(tmp_path, profile):
    real = [json.loads(line) for line in REAL_RUN.read_text().splitlines() if line.strip()]
    first, second = session_of(real, "s-A"), session_of(real, "s-B")
    alone = convert(tmp_path / "a", first, profile) + convert(tmp_path / "b", second, profile)
    together = convert(tmp_path / "ab", interleave(first, second), profile)
    assert together == alone
