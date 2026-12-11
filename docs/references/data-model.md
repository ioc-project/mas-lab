<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Data model: what is stored, by whom, and for what

Trace file format, settings, `trace dump` and `trace compress`: [Trace files](traces.md).

MAS Lab writes several kinds of data. They look alike (JSON files in folders) but each has one job and one owner. This page lists them, so you know which one to keep, move, compress or delete.

A tiny example. One `benchmark run` of one item writes a result row, a run folder, and a cache entry with an event log. If the model was called live, an LLM-cache record exists too. If the scenario publishes a checkpoint, there is a checkpoint file as well. Each is a different thing.

## The stores

| Store | What it holds | Owner (who writes it) | Who reads it | Safe to delete? |
| --- | --- | --- | --- | --- |
| **Events** `traces/events.jsonl` | The append-only record of what happened in one run: LLM calls, tool calls, context parts, governance checks, delegations. | The native observability plugin (`JsonlFileEmitter`, in `mas-ctl`'s run) | Lab steps, plots, KG and OTel converters, `mas-lab telemetry`, the replay UI | Yes, but the run can then only be rerun, not inspected |
| **Streams** `<cache>/streams/*.jsonl` | Off by default (`traces.streams: true` turns it on). The same events again, as frames with an offset and a rolling digest. | `LogChannel` (lab benchmark pipeline) | Nothing reads the files; live subscribers read the in-memory copy | Yes. It is a copy of the events |
| **Run cache entry** `<cache>/traces/<run hash>/` | One whole run, keyed by what the run executes: `run.json` (what was run, which build), `inputs.json`, `result.json` (status, output, time), `traces/`, `checkpoints/`, `refs/`. | `mas-lab benchmark run` | The next `benchmark run` (a hit skips the run), result folders through links | Only through `benchmark clean`, which checks the refs. See [run cache](run-cache.md) |
| **Run folder** `<results>/<scenario>/<item>/<run>/` | What one experiment row used: `run_info.json`, a copy of `result.json`, `.run_ref`, and a `traces` link into the entry. | `mas-lab benchmark run` | Result tables, `benchmark show`, plots | Yes (this is what `clean` does); the entry stays while other refs live |
| **LLM response cache** `llm_cache.json` | One model response per request, so a rerun does not pay again. | The `llm_cache` infra middleware | The same middleware | Yes; the next run calls the model again |
| **Checkpoint** (file) | The restorable state of a session at a point between turns: kernel state, working memory, spec revision, plugin state maps. | `mas-ctl control persist`, a scenario that produces checkpoints | `--load-checkpoint`, `checkpoint fork`, scenario resume. See [snapshots](snapshots.md) | Only if nothing resumes from it |
| **Controller store** (SQLite `runs`, `jobs`) | Which jobs and runs the lab controller started, their status and the path of their log. | The lab controller | The lab UI and API | Yes; the UI forgets the history |
| **Secrets, config, infra** | How to run: keys, endpoints, workspace settings. | The user, `mas-ctl secrets` | Everything at start | No |

## What each needs, in short

- **Events** need the full detail of each call, but not the same prompt many times. Since this change they are stored by `mas.runtime.trace_io`: a large value is written once and later records point to it, and the file is zstd. `mas-ctl trace dump FILE` gives back the plain lines (to grep).
- **A cache entry** needs only what makes a hit valid: a non-empty events file and a `result.json` with `status: ok`. The hash is the key; the metadata (`run.json`, refs) says what built it and who uses it. It does not need the stream files.
- **A checkpoint** needs state, not history. It does not hold events. A resumed session starts with the checkpoint's state and writes new events from there.
- **A journal** (a log from which state could be rebuilt by replaying) does not exist as a separate store today. `events.jsonl` is the closest thing: it is append-only and complete enough to read a run back, but nothing replays it to rebuild kernel state. Restoring state is the checkpoint's job. If a replayable journal is added later, it should reuse the write-once value storage described above, with the same digests, so an event and a checkpoint point at the same stored value instead of holding two copies.

## Who is responsible for what

- The **runtime** owns the shape of an event and the state a checkpoint holds. It never reads config or the environment.
- **`mas-ctl`** reads `config.yaml` (including `traces:`), starts the writer with explicit settings, and owns `mas-ctl trace dump`.
- The **lab** owns the run cache, the run folders, the refs, the stream log and the controller store, and the cleaning commands (`benchmark clean`, `mas-lab trace compress`).
- **Readers** never open `events.jsonl` with plain `open()`; they use `mas.runtime.trace_io` (`open_trace`, `read_events`, `read_trace_text`), which also reads old plain files.

## Size

Biggest first, per run: the events (the prompt is re-sent at each call), then the streams (a copy of the events; off by default, `traces.streams`), then spans, then everything else (kilobytes). Size controls:

- `traces.compression` and `traces.level` in `config.yaml`: zstd by default, `none` for plain text.
- `mas-lab trace compress PATH` rewrites existing caches and results folders in place, one file at a time, each checked by reading it back.
- Remaining cost in the compressed events is mostly `context_part_contributed`: one record per context part per call.
