<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache-llm-import(1)

## NAME

`mas-lab cache llm import` — Seed an LLM cache from run traces

## SYNOPSIS

```text
mas-lab cache llm import SOURCE --cache-path FILE [--name MODEL...] [--dry-run]
```

## DESCRIPTION

Seed an `llm_cache` JSON file from the traces under SOURCE (a benchmark results tree or a trace directory). Each `llm_call_start` / `llm_call_end` pair is imported only when the run completed (`result.json` status not error), the call did not fail, and the answer is one the cache keeps (text, a tool call or parallel tool calls). The key is built from the recorded request (model, messages, offered tools) by the same functions as a live call, so the entry is hit exactly when the live call would be. A provider's reasoning state is not in a trace and is not restored. An entry already in the file is kept. Prints counts per outcome.

## OPTIONS

| Flag | Meaning |
|------|------|
| `SOURCE` | Positional argument. |
| `--cache-path` | llm_cache JSON file to seed (the layer's params.cache_path). |
| `--name` | Only calls to this model (repeatable). |
| `--dry-run` | Report without writing. |

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache tool import`
