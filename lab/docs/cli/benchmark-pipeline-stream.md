<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-benchmark-pipeline-stream(1)

## NAME

`mas-lab benchmark pipeline stream` — Read the telemetry stream a pipeline run serves

## SYNOPSIS

```text
mas-lab benchmark pipeline stream [OPTIONS]
```

## DESCRIPTION

Read a run's telemetry stream from a `pipeline run --stream-port` in another process, one JSON frame a line.

## OPTIONS

| Flag | Meaning |
|------|------|
| `HOST` | Positional argument. |
| `PORT` | Positional argument. |
| `STREAM_ID` | Positional argument. |
| `--token-file` | File holding the token the serving run asks for. |
| `--ca-file` | CA certificate; reads over TLS (wss) when given. |
| `--from-offset` | Resume after this many frames. |
| `--max-frames` | Stop after this many frames. |
| `--idle-timeout` | Stop after this many silent seconds. |

## SEE ALSO

- `mas-lab benchmark`
- `mas-lab benchmark run`
- `mas-lab benchmark list`
- `mas-lab benchmark show`
- `mas-lab benchmark update`
- `mas-lab benchmark rename`
- `mas-lab --help`
