<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache-clear(1)

## NAME

`mas-lab cache clear` — Remove cache entries by tool or all

## SYNOPSIS

```text
mas-lab cache clear STORE (--name NAME... | --all) [--dry-run]
```

## DESCRIPTION

Remove the entries of the named tools or models, or every entry with `--all`. Example: `--name gpt-4o` drops only the gpt-4o answers. `--dry-run` only counts them.

## OPTIONS

| Flag | Meaning |
|------|------|
| `STORE` | Positional argument. |
| `--name` | Only entries of this name: a tool, or a model such as `gpt-4o` (repeatable). `llm` names model entries recorded before the model was stored. |
| `--all` | Every entry. |
| `--dry-run` | Count what would be removed. |

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache list`
- `mas-lab cache clear`
- `mas-lab cache tool import`
