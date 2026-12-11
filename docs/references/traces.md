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
  streams: false      # true also writes each run's events to a streams/ copy
```

- `compression: none` is the old format exactly: plain lines, every value in full. Use it when other tools read `events.jsonl` with a plain `open()` and you cannot change them yet.
- `streams` is off by default. The `streams/` folder of the run cache was a second copy of every run's events, kept for subscribers of a batch; nothing read the files. Turn it on only if you need that copy.
- Only `mas-ctl` reads the file. The runtime and plugins get the setting as an argument.

## Reading traces

Do not open `events.jsonl` with `open()` or `Path.read_text()`: a new file is compressed and holds references. Use one of:

| You | Use |
| --- | --- |
| A shell | `mas-ctl trace dump FILE` or `mas-lab trace dump FILE` (the same command); pipe it to grep or jq. Nothing is kept on disk. |
| A shell, on a run in progress | `mas-ctl trace dump -f FILE` follows the file as the run writes it (a frame at least every half second); `--from-now` skips what is there. |
| Python | `from mas.runtime.trace_io import read_events, load_events, open_trace, read_trace_text, follow_trace` |

`read_events(path)` yields one record at a time (a 250 MB run does not have to fit in memory), `load_events(path)` returns a list, `open_trace(path)` yields plain text lines, `read_trace_text(path)` returns all the text, `follow_trace(path)` waits for more. All of them read old plain files, compressed files, and files written with `compression: none`, so old caches keep working.

Lab steps, plots, the KG and OTel converters and `mas-lab telemetry` all read through these helpers; there is one reader, not one per tool.

## Compressing existing traces

```bash
mas-lab trace compress --dry-run ~/.cache/mas/traces   # report the saving, change nothing
mas-lab trace compress ~/.cache/mas/traces             # do it
```

- It finds `events.jsonl` and `streams/*.jsonl` files under each path (a run cache, a results folder, a single file) and does them one at a time.
- Each compressed copy is written next to the file, read back, and compared record by record with the original. Only then does it replace the original, with one rename. The file keeps its name, its modification time and its permissions (a frozen run stays read-only).
- It never needs a second full copy of the data (the temporary copy is the small one). If you stop it, the original is untouched; run it again to continue. Files already compressed are skipped.
- Files written in the last two minutes are skipped (`--min-age`), since a run may still be writing them.
- Examples: 4.97 GB of Aether traces became 54 MB; 15 GB of a communication study, 0.2 GB.

## Migrating from an older version

- **Breaking:** a plain `open()` of a trace written by this version shows compressed bytes. Change such code to `mas.runtime.trace_io` (above), or set `traces: {compression: none}`.
- Old traces stay readable as they are. Compress them when you need the space.
- The `streams/` copy is no longer written unless `traces.streams: true`. Existing `streams/` files can be deleted or compressed.
- A rerun that replayed runs from the cache used to append the whole stream again to the same file (3 or 4 copies). A stream file is now rewritten from its first record.
- Tools that grep `events.jsonl` directly: pipe `mas-ctl trace dump` into grep instead.

## Developers

- `mas.runtime.trace_io` is the one place that knows the format: `TraceWriter` (what the native observability plugin writes through), `BlobPacker` and `BlobResolver` (write-once values), and the readers above.
- The markers in a file are `{"$mas.blob": digest, "v": value}` (first occurrence), `{"$mas.ref": digest}` (later) and `{"$mas.derive": "messages"}` (a state's content that is the JSON of the record's own messages). Digests are global to the file, so two writers on one path still resolve.
- Zstd output is written as whole frames, so two writers on one path never interleave inside a frame.
