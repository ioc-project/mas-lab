#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Trace files: large values once, zstd, readers see the records that were written."""

from __future__ import annotations

import json
import os

import pytest
from mas.library.standard.lib.observability.trace_compress import compress_tree
from mas.library.standard.lib.observability.trace_io import (
    ZSTD_MAGIC,
    BlobPacker,
    TraceWriter,
    canonical_json,
    is_zstd,
    load_events,
    open_trace,
    read_trace_text,
)


def _conversation(calls: int = 12) -> list[dict]:
    """Each LLM call re-sends the whole growing prompt, as the runtime does."""
    msgs: list[dict] = []
    out: list[dict] = []
    for i in range(calls):
        msgs = [*msgs, {"role": "user", "content": f"question {i} " + "x" * 400}]
        prompt = canonical_json(msgs)
        out.append(
            {"kind": "processing_call_start", "agent_id": "a", "messages": list(msgs), "state_out_content": prompt}
        )
        out.append({"kind": "llm_call_start", "agent_id": "a", "messages": list(msgs), "state_in_content": prompt})
        out.append({"kind": "llm_call_end", "agent_id": "a", "state_in_content": prompt, "output": "ok"})
    return out


@pytest.mark.parametrize("compression", ["zstd", "none"])
def test_records_read_back_as_written(tmp_path, compression):
    path = tmp_path / "events.jsonl"
    records = _conversation()
    writer = TraceWriter(path, compression=compression)
    for rec in records:
        writer.write(rec)
    writer.close()
    assert is_zstd(path) is (compression == "zstd")
    assert load_events(path) == records


def test_size_grows_with_new_content_not_with_prompt_length():
    def packed(calls: int) -> int:
        packer = BlobPacker()
        return sum(len(json.dumps(packer.pack(rec))) for rec in _conversation(calls))

    plain = sum(len(json.dumps(r)) for r in _conversation(40))
    assert packed(40) < plain / 4
    # Doubling the calls roughly doubles the file (linear), it does not quadruple it.
    assert packed(80) < packed(40) * 2.6


def test_compression_none_writes_the_old_plain_lines(tmp_path):
    path = tmp_path / "events.jsonl"
    records = _conversation(3)
    w = TraceWriter(path, compression="none")
    for rec in records:
        w.write(rec)
    w.close()
    assert path.read_text(encoding="utf-8") == "".join(json.dumps(r) + "\n" for r in records)


def test_plain_files_and_unreferenced_values_pass_through(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"kind": "a"}\n\n{"kind": "b", "n": 1}\n', encoding="utf-8")
    assert [r["kind"] for r in load_events(path)] == ["a", "b"]
    assert read_trace_text(path).count("\n") == 2


def test_json_schema_ref_in_a_record_is_not_a_reference(tmp_path):
    path = tmp_path / "events.jsonl"
    rec = {"kind": "x", "tools": [{"$ref": "#/defs/a"}], "schema": {"$ref": "#/defs/b", "pad": "p" * 600}}
    w = TraceWriter(path)
    w.write(rec)
    w.write(rec)
    w.close()
    assert load_events(path) == [rec, rec]


def test_reference_to_a_value_never_written_is_an_error(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"kind": "x", "output": {"$mas.ref": "deadbeef"}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="never wrote"):
        load_events(path)


def test_two_writers_on_one_path_do_not_break_frames(tmp_path):
    path = tmp_path / "events.jsonl"
    a = TraceWriter(path)
    b = TraceWriter(path)
    a.write({"kind": "a"})
    a.flush()
    b.write({"kind": "b"})
    b.close()
    a.write({"kind": "a2"})
    a.close()
    assert sorted(r["kind"] for r in load_events(path)) == ["a", "a2", "b"]


def test_a_file_cut_between_frames_still_reads(tmp_path):
    path = tmp_path / "events.jsonl"
    w = TraceWriter(path)
    w.write({"kind": "first"})
    w.flush()  # the frame is on disk; the process dies before the next one
    assert path.read_bytes()[:4] == ZSTD_MAGIC
    with open_trace(path) as lines:
        assert json.loads(next(iter(lines)))["kind"] == "first"
    w.close()


def test_compress_tree_in_place_is_safe_and_idempotent(tmp_path):
    events = tmp_path / "e1" / "traces" / "events.jsonl"
    events.parent.mkdir(parents=True)
    records = _conversation()
    events.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    second = tmp_path / "e2" / "traces" / "events.jsonl"
    second.parent.mkdir(parents=True)
    second.write_text(json.dumps(records[0]) + "\n", encoding="utf-8")
    link = tmp_path / "result" / "events.jsonl"
    link.parent.mkdir()
    link.symlink_to(events)
    old = os.stat(events).st_mtime
    os.utime(events, (old - 1000, old - 1000))
    os.utime(second, (old - 1000, old - 1000))
    before = events.stat().st_size

    dry = compress_tree(tmp_path, dry_run=True)
    assert dry.compressed == 2 and not is_zstd(events)
    assert not list(tmp_path.rglob("*.compressing"))

    report = compress_tree(tmp_path)
    assert report.compressed == 2 and report.saved > 0 and events.stat().st_size < before
    assert is_zstd(events) and load_events(link) == records  # the link still works
    assert int(events.stat().st_mtime) == int(old - 1000)
    assert load_events(second) == [records[0]]

    again = compress_tree(tmp_path)
    assert again.compressed == 0 and again.skipped["already compressed"] == 2


def test_compress_tree_leaves_a_file_it_cannot_read_and_skips_active_files(tmp_path):
    bad = tmp_path / "traces" / "events.jsonl"
    bad.parent.mkdir()
    bad.write_text("not json\n", encoding="utf-8")
    os.utime(bad, (1, 1))
    notes: list[str] = []
    report = compress_tree(tmp_path, on_file=lambda p, what: notes.append(what))
    assert report.skipped == {"failed": 1} and bad.read_text() == "not json\n"
    assert not list(tmp_path.rglob("*.compressing"))

    live = tmp_path / "live" / "traces" / "events.jsonl"
    live.parent.mkdir(parents=True)
    live.write_text('{"kind": "x"}\n', encoding="utf-8")
    assert compress_tree(live.parent.parent).skipped and not is_zstd(live)


def test_compress_tree_handles_a_frozen_read_only_run(tmp_path):
    folder = tmp_path / "frozen" / "traces"
    folder.mkdir(parents=True)
    events = folder / "events.jsonl"
    records = _conversation(4)
    events.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    os.utime(events, (1, 1))
    events.chmod(0o444)
    folder.chmod(0o555)
    try:
        report = compress_tree(tmp_path)
        assert report.compressed == 1 and is_zstd(events) and load_events(events) == records
        assert oct(events.stat().st_mode & 0o777) == "0o444" and oct(folder.stat().st_mode & 0o777) == "0o555"
    finally:
        folder.chmod(0o755)


def _big(i: int) -> dict:
    import hashlib

    return {"kind": "x", "i": i, "text": hashlib.sha256(str(i).encode()).hexdigest() * 8}


@pytest.mark.parametrize("compression", ["zstd", "none"])
def test_max_bytes_stops_the_file_with_one_typed_marker(tmp_path, compression: str) -> None:
    path = tmp_path / "events.jsonl"
    writer = TraceWriter(path, compression=compression, frame_bytes=1, max_bytes=3000)
    for i in range(60):
        writer.write(_big(i))
    writer.close()
    assert writer.truncated == "trace_max_bytes"
    records = load_events(path)
    marker = records[-1]
    assert marker["kind"] == "trace_truncated" and marker["reason"] == "trace_max_bytes"
    assert marker["max_bytes"] == 3000 and marker["dropped"] > 0
    assert [r["i"] for r in records[:-1]] == list(range(len(records) - 1))  # a clean prefix
    assert len(records) - 1 < 60
    assert path.stat().st_size <= 3000 + 400  # the cap plus one marker
    assert sum(1 for r in records if r["kind"] == "trace_truncated") == 1


def test_no_max_bytes_writes_everything(tmp_path) -> None:
    path = tmp_path / "events.jsonl"
    writer = TraceWriter(path)
    for i in range(60):
        writer.write(_big(i))
    writer.close()
    assert writer.truncated is None and len(load_events(path)) == 60


@pytest.mark.parametrize("bad", [0, -5, True])
def test_max_bytes_must_be_a_positive_integer(tmp_path, bad: object) -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        TraceWriter(tmp_path / "e.jsonl", max_bytes=bad)  # type: ignore[arg-type]


def test_a_zstd_frame_that_crosses_the_cap_is_cut_to_the_records_that_fit(tmp_path) -> None:
    # Kills: the frame crossing the cap being dropped whole, losing up to a frame (256 KB) of the newest records.
    path = tmp_path / "events.jsonl"
    writer = TraceWriter(path, max_bytes=3000)  # the default frame size: every record sits in one buffered frame
    for i in range(60):
        writer.write(_big(i))
    writer.close()
    records = load_events(path)
    kept = [r for r in records if r["kind"] == "x"]
    assert writer.truncated == "trace_max_bytes" and records[-1]["kind"] == "trace_truncated"
    assert [r["i"] for r in kept] == list(range(len(kept)))  # a clean prefix
    assert len(kept) > 3  # about 3 KB of records are kept, not none
    assert records[-1]["dropped"] == 60 - len(kept)
    assert path.stat().st_size <= 3000 + 400
