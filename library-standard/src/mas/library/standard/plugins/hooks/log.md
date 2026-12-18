<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# log — one log line per lifecycle event

| Field | Value |
|-------|--------|
| **ID** | `log` |
| **Type** | `lifecycle_hook` |
| **URN** | `mas.lifecycle_hook.log` |
| **Implementation** | `LogHook` in `mas.library.standard.plugins.hooks.log_hook` |
| **Parameters** | `level` (optional, `debug`, `info` or `warning`, default `info`) |
| **Blocking** | no: the line is written on the hook's own worker (a row may say `blocking: true`) |
| **Events** | `exposure.opened`, `exposure.closed`, `run.started`, `run.ended` |

Writes `hook <id>: <event> [<agent>]` through the logger `mas-ctl` gives the hook, which masks every value revealed through `ctx.reveal`. It does nothing else: no network, no file, no state. Use it to see when a hook row fires, or as the smallest example of a hook. See [Lifecycle hooks](../../../../../../../docs/references/lifecycle-hooks.md).
