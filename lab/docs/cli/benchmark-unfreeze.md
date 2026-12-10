<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-benchmark-unfreeze(1)

## NAME

`mas-lab benchmark unfreeze` — Let benchmark run rerun, overwrite or clean frozen runs again

## SYNOPSIS

```text
mas-lab benchmark unfreeze RESULTS_DIR [OPTIONS]
```

## DESCRIPTION

Turn the frozen ref of each frozen run folder under `RESULTS_DIR` back into a plain ref of its run-cache entry. An entry stays frozen while another run folder has a frozen ref in it. The runs then follow the usual cache rules again: a run whose hash changed, or a run under `--force`, runs again.

## OPTIONS

| Flag | Meaning |
|------|------|
| `RESULTS_DIR` | Positional argument. |
| `--trace-cache` | Trace-cache directory of the runs (default: MAS_TRACE_CACHE, then $XDG_CACHE_HOME/mas/traces). |
| `--dry-run` | List the runs without changing anything. |

## SEE ALSO

- `mas-lab benchmark freeze`
- `mas-lab benchmark run`
- `mas-lab --help`
