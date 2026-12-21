<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-benchmark-pipeline-run(1)

## NAME

`mas-lab benchmark pipeline run` — Execute a pipeline YAML

## SYNOPSIS

```text
mas-lab benchmark pipeline run [OPTIONS]
```

## DESCRIPTION

Execute a pipeline YAML.

## OPTIONS

| Flag | Meaning |
|------|------|
| `PIPELINE_YAML` | Positional argument. |
| `--only` | Run only these steps (dependencies included automatically). |
| `--force` | Force-rerun these steps (ignore cache). |
| `--var` | Template variable(s) used in step config (e.g. --var events_jsonl=/path/events.jsonl). |
| `--dry-run` | Propagate dry_run=True to every step: execute each step but skip real I/O. |
| `--parallel`, `--no-parallel` | Run independent steps concurrently (cap max_active). Default on. Pass --no-parallel to serialize for debugging. Incremental fork consumers fold records as they arrive. |
| `-o`, `--output-dir` | Override the pipeline's base output directory. |
| `--stream-port` | Serve the run's telemetry channel (mas-stream/1 WebSocket) on this port while the pipeline runs; 0 picks one. Another process reads it with `mas-lab benchmark pipeline stream`. |
| `--stream-host` | Interface the stream is served on. |
| `--stream-token-file` | File holding the token a reader must present (required when --stream-host is not loopback). |
| `--stream-cert` | TLS certificate for the stream (with --stream-key). |
| `--stream-key` | TLS private key for the stream. |

## SEE ALSO

- `mas-lab benchmark`
- `mas-lab benchmark run`
- `mas-lab benchmark list`
- `mas-lab benchmark show`
- `mas-lab benchmark update`
- `mas-lab benchmark rename`
- `mas-lab --help`
