<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache-list(1)

## NAME

`mas-lab cache list` — Count or list cache entries per name

## SYNOPSIS

```text
mas-lab cache list STORE [--name NAME]... [--keys]
```

## DESCRIPTION

Count the entries of STORE per name: the tool for a tool entry, the model for an LLM entry (`llm` when an older entry did not store its model). `--keys` prints one line per entry: key, name, layer.

## OPTIONS

| Flag | Meaning |
|------|------|
| `STORE` | Positional argument. |
| `--name` | Only entries of this name: a tool, or a model such as `gpt-4o` (repeatable). `llm` names model entries recorded before the model was stored. |
| `--keys` | Print one line per entry instead of counts. |

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache list`
- `mas-lab cache clear`
- `mas-lab cache tool import`
