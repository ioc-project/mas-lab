<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-dataset-eval(1)

## NAME

`mas-lab dataset eval` — Score answer relevancy for every I/O level in extracted.json

## SYNOPSIS

```text
mas-lab dataset eval [OPTIONS] ITEM_DIR
```

## DESCRIPTION

Score answer relevancy for every I/O level in `extracted.json` (run `mas-lab dataset extract` first); writes `eval.json`.

## OPTIONS

| Flag | Meaning |
|------|------|
| `ITEM_DIR` | Positional argument. |
| `--api-base` | OpenAI-compatible endpoint (or `$LITELLM_BASE_URL`). |
| `--api-key` | API key or env-var reference (default: `$OPENAI_API_KEY`). |
| `--model` | Judge model identifier (default `openai/gpt-4o-mini`). |
| `--no-write` | Print the report to stdout instead of writing `eval.json`. |

## SEE ALSO

- `mas-lab`
- `mas-lab dataset`
- `mas-lab benchmark run`
- `mas-lab --help`
