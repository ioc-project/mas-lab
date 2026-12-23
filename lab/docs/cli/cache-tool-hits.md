<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache-tool-hits(1)

## NAME

`mas-lab cache tool hits` — List a run's tool calls that have a cache entry

## SYNOPSIS

```text
mas-lab cache tool hits RUN_DIR --cache-dir DIR --agent MANIFEST... [--overlay YAML...]
```

## DESCRIPTION

List the tool calls under RUN_DIR whose key has an entry in the tool cache, with the call's duration in the trace and the stored duration of the original (real) call. A hit has a near-zero trace duration; use the list to find runs answered from the cache and rerun them for a final dataset. Keys are computed as for a live call (tools instantiated from `--agent` / `--overlay`).

## OPTIONS

| Flag | Meaning |
|------|------|
| `RUN_DIR` | Positional argument. |
| `--cache-dir` | tool_cache directory. |
| `--agent` | Agent manifest whose spec.tools are instantiated for the hooks (repeatable). |
| `--overlay` | Agent overlay applied before instantiating tools (repeatable). |

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache tool import`
- `mas-lab cache tool hits`
