<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-trace-dump(1)

## NAME

`mas-lab trace dump` — Print a stored trace as plain JSONL

## SYNOPSIS

```text
mas-lab trace dump [OPTIONS] PATH
```

## DESCRIPTION

Print a trace file as the plain JSONL that was written: decompressed, with every value that was stored once put back. Pipe it to grep or jq; nothing is kept on disk. It is the same command as `mas-ctl trace dump`. Plain files work too.

## OPTIONS

| Flag | Meaning |
|------|------|
| `PATH` | Positional argument. The trace file. |
| `-o`, `--output` | Write here instead of stdout. |
| `-f`, `--follow` | Keep reading while a run still writes the file (Ctrl-C to stop). |
| `--from-now` | With `--follow`: skip what is already in the file. |

## SEE ALSO

- `mas-lab`
- `mas-lab init`
- `mas-lab config`
- `mas-lab check`
- `mas-lab check-config`
- `mas-lab validate`
- `mas-lab --help`
