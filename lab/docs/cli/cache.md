<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-cache(1)

## NAME

`mas-lab cache` — Inspect, clear and seed call caches

## SYNOPSIS

```text
mas-lab cache COMMAND [ARGS]...
```

## DESCRIPTION

Inspect, clear and seed the call caches of the `llm_cache` and `tool_cache` infra middleware. A STORE is a `cache_dir` directory (one file per entry, `<key[:2]>/<key>.json`) or a `cache_path` JSON file.

| Command | Summary |
|---|---|
| `list` | Count entries per name, or list keys |
| `clear` | Remove entries by name or all |
| `llm import` | Seed an LLM cache from earlier run traces |
| `tool import` | Seed a tool cache from earlier run traces |

## OPTIONS

This command takes no extra flags. See `--help` for inherited group options.

## SEE ALSO

- `mas-lab cache`
- `mas-lab cache list`
- `mas-lab cache clear`
- `mas-lab cache llm import`
- `mas-lab cache tool import`
