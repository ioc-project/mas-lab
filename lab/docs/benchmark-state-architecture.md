<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Benchmark run state and locking

This page explains how `mas-lab benchmark run` tracks progress, skips finished work, and stays safe under concurrent invocations. Read it when a re-run does not behave as you expect.

Prerequisite: [benchmark.md](benchmark.md) (execution and pipeline phases).

Smallest working command: re-run `mas-lab benchmark run experiment.yaml --progress`. Finished work is skipped.

## Phases

```text
validate YAML → schedule (scenario × item × run) → execute runs → post pipeline
```

| Phase | Skip when |
|-------|-----------|
| Run execution | Trace fingerprint matches cache (`run_info.json` + content hash) |
| Pipeline step | Step fingerprint unchanged (`.cache/<step>.fingerprint`) |

Re-run the same command to resume or refresh outputs:

```bash
mas-lab benchmark run experiment.yaml --progress
```

Force re-execution with one of these:

- `--force` re-executes runs.
- `benchmark pipeline run ... --force STEP` re-executes one step.
- `benchmark step restart RUN STEP_ID` restarts a step of a finished benchmark.

## Trace cache

The **trace cache** stores the `events.jsonl` traces of completed runs. A later run with the same fingerprint reuses them.

The cache root resolves in this order:

1. `--trace-cache`
2. The experiment YAML
3. `MAS_TRACE_CACHE`
4. `$XDG_CACHE_HOME/mas/traces/`

`mas-lab config` prints the effective path. A run folder points into the cache (`.run_ref` and a `traces` link) instead of copying the JSONL, and the entry keeps one ref per run folder that uses it (`<entry>/refs/`). [How the run cache works](../../docs/references/run-cache.md) explains hashes, refs, cleaning and freezing.

Configure: [docs/user-config.md](../../docs/user-config.md).

A cache entry holds what was run (`run.json`, `inputs.json`) and what it produced (`result.json`, `traces/`). Which experiment, scenario and run used it is in the run folder's `run_info.json`: several experiments can share one entry.

### Frozen runs

`mas-lab benchmark freeze RESULTS_DIR` keeps the runs of a results folder as the good ones: the ref of each run folder that finished `ok` becomes a frozen ref. A frozen run is a hit even with `--force` or a changed run hash, and nothing rewrites it; an entry with a frozen ref is reused, never emptied. `--force`, `benchmark clean` and the stale-scenario clean skip frozen runs and frozen entries. `mas-lab benchmark unfreeze RESULTS_DIR` turns them back into plain refs ([freeze](cli/benchmark-freeze.md)).

## Advisory lock

Each experiment output directory holds a PID-based lock (`.benchmark.lock`). The lock stops two `benchmark run` processes from corrupting the same tree.

Break a stale lock (dead PID) with `--force-lock`. Do not use `--force`: it re-executes the runs.

Implementation: [`lab/components/bench/src/mas/lab/benchmark/lock.py`](../components/bench/src/mas/lab/benchmark/lock.py).

## Inspect state

```bash
mas-lab benchmark show RUN                     # details of a benchmark (RUN: its folder name under the labs root, or its path)
mas-lab benchmark show labs/my.lab -r -d run    # tree of a lab or experiment, per-run status
mas-lab benchmark list --limit 10
```

## Related

- [Experiments and analysis](../../docs/tutorials/03-experiments-and-analysis/README.md) — caching and reproducibility
- [pipeline.md](pipeline.md) — step fingerprints and `depends_on`
