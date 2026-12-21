<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Trace files: storage, config, reading and compressing

A run writes its events to `traces/events.jsonl`. This page says how that file is stored, how to read it, how to shrink old ones, and what changed for users of older versions. For what the events mean, see the [event model](event-model.md); for how traces relate to the run cache, checkpoints and the LLM cache, see the [data model](data-model.md).

A tiny example. Read the tool calls of a run, whatever way the file is stored:

```bash
mas-ctl trace dump run/traces/events.jsonl | grep '"kind": "tool_call_end"'
```

## How the file is stored

By default `events.jsonl` is zstd compressed, and a large value is written once:

- A prompt grows by a few messages per LLM call, but each call used to write the whole prompt again, several times (the call's request, its context, its result). A value of 256 characters or more (a message, a state's content) is now written in full the first time and later records point to it. A prompt that only grew is stored as the old prompt plus its new messages. The file grows with what is new, not with the length of the prompt.
- The file keeps its name. A reader tells zstd from plain text by the first four bytes, so no file name or path changes and cache keys do not change.

Example, one run with 279 LLM calls: 780 MB plain, about 7.5 MB with plain zstd, smaller again with the values written once (a 244 MB sample: 3.2 MB with zstd alone, 2.3 MB with both).

What stays large: one `context_part_contributed` record per context part per call.

## Settings

In `config.yaml` (workspace or user):

```yaml
traces:
  compression: zstd   # zstd (default) or none
  level: 3            # zstd level
  max_bytes: 500000000   # optional cap on one run's events.jsonl on disk; unset (default) is no cap
```

- `compression: none` is the old format exactly: plain lines, every value in full. Use it when other tools read `events.jsonl` with a plain `open()` and you cannot change them yet.
- `max_bytes` caps the size on disk of each run's `events.jsonl` (the compressed size for zstd). Unset, the default, is no cap. A write that would take the file past the cap is not made: the file gets one last record `{"kind": "trace_truncated", "reason": "trace_max_bytes", "max_bytes": ..., "bytes_written": ..., "dropped": ...}`, every later record is dropped, and a warning is logged. The file ends at most one marker line over the cap, and the zstd frame that crossed the cap (up to 256 KB or half a second of records) is dropped whole. The run itself goes on; it is the trace that stops. A native observability sink can also take `max_bytes` in its own `spec.observability` entry. `mas-lab telemetry show` prints the marker.
- Only `mas-ctl` reads the file. The runtime and plugins get the setting as an argument.
- A compaction leaves a `context_compaction` record in `events.jsonl`: `reason` (`threshold`: the history or the live turn went over its budget; `overflow`: the provider refused the prompt as too long and it was assembled again), `scope` (`history`, `turn`, `request`), `rows_before` and `rows_after`, and for the live turn `tokens_before`, `tokens_after`, `threshold_ratio` and `summarized` (false when no summary could be made and the rounds were kept). An `overflow` record carries `token_scale` and, when the provider stated it, `reported_input_tokens`.
- A limit that changes what a run does leaves a `limit_applied` record: `limit` (`summary_input_tokens`, `summary_unavailable` or `archive_max_bytes`), `action` (`trim`, `drop`, `kept_verbatim`, `kept_in_memory`, `no_cap_unknown_model`), `limit_value`, and the sizes involved (`estimated_tokens` and `left_out` for the summary call; `reason`, `dropped_exchanges` and `kept_exchanges` when no summary was made: no engine, no summarizer bound, an empty answer, a failed call, or the `drop` summarizer; `bytes_on_disk`, `chunk_bytes` and `chunk_id` for the archive). One record per decision, never repeated for the same chunk. With `on_overflow: error` there is no record: the run stops with an error that names the limit (or the cause) and the numbers. A chunk the archive refuses when a turn is committed is recorded when the compaction pass that follows runs.

## Reading traces

Do not open `events.jsonl` with `open()` or `Path.read_text()`: a new file is compressed and holds references. Use one of:

| You | Use |
| --- | --- |
| A shell | `mas-ctl trace dump FILE` or `mas-lab trace dump FILE` (the same command); pipe it to grep or jq. Nothing is kept on disk. |
| A shell, on a run in progress | `mas-ctl trace dump -f FILE` follows the file as the run writes it (a frame at least every half second); `--from-now` skips what is there. |
| Python | `from mas.library.standard.lib.observability.trace_io import read_events, load_events, open_trace, read_trace_text, follow_trace` |

`read_events(path)` yields one record at a time (a 250 MB run does not have to fit in memory), `load_events(path)` returns a list, `open_trace(path)` yields plain text lines, `read_trace_text(path)` returns all the text, `follow_trace(path)` waits for more. All of them read old plain files, compressed files, and files written with `compression: none`, so old caches keep working.

Lab steps, plots, the KG and OTel converters and `mas-lab telemetry` all read through these helpers; there is one reader, not one per tool.

## Compressing existing traces

```bash
mas-lab trace compress --dry-run ~/.cache/mas/traces   # report the saving, change nothing
mas-lab trace compress ~/.cache/mas/traces             # do it
```

- It finds `events.jsonl` files under each path (a run cache, a results folder, a single file) and does them one at a time.
- Each compressed copy is written next to the file, read back, and compared record by record with the original. Only then does it replace the original, with one rename. The file keeps its name, its modification time and its permissions (a frozen run stays read-only).
- It never needs a second full copy of the data (the temporary copy is the small one). If you stop it, the original is untouched; run it again to continue. Files already compressed are skipped.
- Files written in the last two minutes are skipped (`--min-age`), since a run may still be writing them.
- Examples: 4.97 GB of Aether traces became 54 MB; 15 GB of a communication study, 0.2 GB.

## Migrating from an older version

- **Breaking:** a plain `open()` of a trace written by this version shows compressed bytes. Change such code to `mas.library.standard.lib.observability.trace_io` (above), or set `traces: {compression: none}`.
- Old traces stay readable as they are. Compress them when you need the space.
- The `streams/` folder (a second copy of every run's events) and `traces.streams` are gone. Live readers get the events from memory while a run executes and from `events.jsonl` after it; delete old `streams/` folders.
- Tools that grep `events.jsonl` directly: pipe `mas-ctl trace dump` into grep instead.

## Developers

- `mas.library.standard.lib.observability.trace_io` is the one place that knows the format: `TraceWriter` (what the native observability plugin writes through), `BlobPacker` and `BlobResolver` (write-once values), and the readers above.
- The markers in a file are `{"$mas.blob": digest, "v": value}` (first occurrence), `{"$mas.ref": digest}` (later) and `{"$mas.derive": "messages"}` (a state's content that is the JSON of the record's own messages). Digests are global to the file, so two writers on one path still resolve.
- Zstd output is written as whole frames, so two writers on one path never interleave inside a frame.
