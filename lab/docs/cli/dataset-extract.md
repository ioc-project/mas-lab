<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-dataset-extract(1)

## NAME

`mas-lab dataset extract` — Extract multi-level I/O from a benchmark run item directory

## SYNOPSIS

```text
mas-lab dataset extract [OPTIONS] ITEM_DIR
```

## DESCRIPTION

Extract multi-level I/O from a benchmark run item directory (`extracted.json`).

## OPTIONS

| Flag | Meaning |
|------|------|
| `ITEM_DIR` | Positional argument. |
| `-o`, `--output` | Output JSON path (default: `<item_dir>/extracted.json`). |

## SEE ALSO

- `mas-lab`
- `mas-lab dataset`
- `mas-lab benchmark run`
- `mas-lab --help`
