<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache-tool-import(1)

## NAME

`mas-lab cache tool import` — Seed a tool cache from run traces

## SYNOPSIS

```text
mas-lab cache tool import SOURCE --cache-dir DIR --agent MANIFEST... [--overlay YAML...] [--name NAME...] [--dry-run]
```

## DESCRIPTION

Seed a `tool_cache` directory from the traces under SOURCE (a benchmark results tree or a trace directory). Each `tool_call_start` / `tool_call_end` pair is imported only when the run completed (`result.json` status not error), the call succeeded by the live rule (no failure code, `may_cache_result`, `--uncacheable-pattern`), the tool's `cache_key` hook accepts it, and the version recorded on `tool_call_end` equals the tool's current `cache_version`. Calls recorded before versions existed are skipped unless `--assume-version TOOL=V` says which version they had. Each imported entry stores the original call's start, end and duration from the trace. Tools are instantiated from `--agent` manifests (with `--overlay`) so a `cache_key` hook that needs its backend can run. The key is the same as for a live call. Prints counts per tool and outcome.

## OPTIONS

| Flag | Meaning |
|------|------|
| `SOURCE` | Positional argument. |
| `--cache-dir` | tool_cache directory to seed (the middleware's params.cache_dir). |
| `--agent` | Agent manifest whose spec.tools are instantiated for the hooks (repeatable). |
| `--overlay` | Agent overlay applied before instantiating tools (repeatable), as in the run. |
| `--name` | Only this tool (repeatable). |
| `--uncacheable-pattern` | Regex; matching results are skipped (as params.uncacheable_patterns). |
| `--assume-version` | Treat TOOL's calls that record no version (older traces) as cache_version VERSION. |
| `--dry-run` | Report without writing. |

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache list`
- `mas-lab cache clear`
- `mas-lab cache llm import`
