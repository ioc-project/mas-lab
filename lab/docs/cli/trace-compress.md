<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-trace-compress(1)

## NAME

`mas-lab trace compress` — Compress events.jsonl and streams/ files in place

## SYNOPSIS

```text
mas-lab trace compress [OPTIONS] PATHS...
```

## DESCRIPTION

Compress `events.jsonl` and `streams/` files under each PATH, in place, one file at a time. The compressed copy is written next to the file, read back and compared with it, and only then replaces it. The file keeps its name. Files that are already compressed are skipped, so it is safe to run again or to stop it and start it again.

## OPTIONS

| Flag | Meaning |
|------|------|
| `PATHS` | Positional argument. Cache or results folders, or single files. |
| `--level` | zstd level (default 3). |
| `--dry-run` | Compress to a temporary file, report the saving, change nothing. |
| `--min-age` | Skip files written to in the last N seconds (default 120). |
| `-v`, `--verbose` | Print every file. |

## SEE ALSO

- `mas-lab`
- `mas-lab init`
- `mas-lab config`
- `mas-lab check`
- `mas-lab check-config`
- `mas-lab validate`
- `mas-lab --help`
