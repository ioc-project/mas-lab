<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-benchmark-freeze(1)

## NAME

`mas-lab benchmark freeze` — Keep the runs of a results folder as the good ones

## SYNOPSIS

```text
mas-lab benchmark freeze RESULTS_DIR [OPTIONS]
```

## DESCRIPTION

Each run folder (`<scenario>/item<N>/r<K>`) is a ref of the run-cache entry it points at (a file in `<entry>/refs/`). For each run folder under `RESULTS_DIR` whose run finished `ok`, the command turns that ref into a frozen ref. `RESULTS_DIR` is a results folder, a scenario folder, an item folder or one run folder. See [How the run cache works](../../../docs/references/run-cache.md).

`mas-lab benchmark run` then keeps a frozen run as a hit, with the entry it points at, even with `--force`, a disabled run cache or a changed run hash, and writes nothing in its folder. An entry with a frozen ref is reused by every run with its hash, `--force` included, and is never emptied. `--force`, `mas-lab benchmark clean`, the stale-scenario clean (`--clean-stale`), `mas-lab benchmark runs merge` and `mas-lab benchmark step restart` leave frozen runs and their entries in place.

Frozen runs are uncommon and can skew results if you forget them, so they are never silent: every `mas-lab benchmark run` that meets one logs a warning with the count and the first runs, and `mas-lab benchmark show` prints one.

A run without a complete run-cache entry (`result.json` with `status: ok` and a non-empty `traces/events.jsonl`) is not frozen; the command says why.

```bash
mas-lab benchmark freeze ~/.local/share/mas/labs/my-experiment
mas-lab benchmark freeze ~/.local/share/mas/labs/my-experiment/baseline   # one scenario
```

## OPTIONS

| Flag | Meaning |
|------|------|
| `RESULTS_DIR` | Positional argument. |
| `--trace-cache` | Trace-cache directory of the runs (default: MAS_TRACE_CACHE, then $XDG_CACHE_HOME/mas/traces). |
| `--dry-run` | List the runs without changing anything. |

## SEE ALSO

- `mas-lab benchmark unfreeze`
- `mas-lab benchmark run`
- `mas-lab benchmark clean`
- `mas-lab --help`
