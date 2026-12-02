<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-dataset-show(1)

## NAME

`mas-lab dataset show` — Print the prompt of one dataset item

## SYNOPSIS

```text
mas-lab dataset show [OPTIONS] DATASET ITEM_ID
```

## DESCRIPTION

Print the prompt of one item, as the dataset manifest maps it. Meant for a command substitution: `mas-ctl chat AGENT -q "$(mas-lab dataset show DATASET ITEM_ID)"`.

## OPTIONS

| Flag | Meaning |
|------|------|
| `DATASET` | Positional argument: the dataset manifest (YAML). |
| `ITEM_ID` | Positional argument: the item id. |
| `--json` | Print the whole item (inputs, expectations, metadata) as JSON. |

## SEE ALSO

- `mas-lab`
- `mas-lab dataset`
- `mas-lab benchmark run`
- `mas-lab --help`
