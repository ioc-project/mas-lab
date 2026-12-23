<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Tool scheduler reference

**Packages:** `library-standard/` (`ToolSchedulerLayer`, `type: layer`; groups in `lib/tool_scheduler`; slots in `lib/llm_scheduler`) · **Schema:** [`infra-tool-scheduler-params.schema.yaml`](../schemas/runtime/fragments/infra-tool-scheduler-params.schema.yaml) · **Layer id:** `tool_scheduler`

The `tool_scheduler` layer limits how many calls of a tool, or of a group of tools, run at once on one host.
Use it when many parallel runs call a tool backed by one slow or fragile service. Example: with `max_concurrent: 4` on the group `ticketing`, the fifth call waits until one of the four ends.

It is the tool-call counterpart of [`llm_scheduler`](../manifests/llm-scheduler.md) and uses the same slot store, so both share their properties. Off unless declared; it schedules only the tools its groups cover.

## Manifest

```yaml
apiVersion: infra/v1
kind: InfraMiddleware
metadata:
  name: tool-scheduler
spec:
  layer: tool_scheduler
  for: [tool]
  params:
    groups:
      backend:                      # tools that hit one service share its slots
        tools: [query_backend, plan_change]
        max_concurrent: 1
      rest:
        tools: "*"                  # any other tool
        max_concurrent: 8
        per_tool: true              # 8 per tool, not 8 in total
    # state_path: .cache/tool-slots.json
    # warn_after_s: 300
    # warn_every_s: 60
    # queue_info_after_s: 60
```

Put `tool_cache` outside it (the cache has the higher priority), so a hit returns before the scheduler and never waits for a slot.

| Param | Default | Meaning |
| --- | --- | --- |
| `groups` | required | `{<name>: {tools, max_concurrent, per_tool}}` |
| `groups.<name>.tools` | `"*"` | Tool names sharing the slots, or `"*"` for any tool no other group names |
| `groups.<name>.max_concurrent` | required | Calls of the group running at once (`>= 1`) |
| `groups.<name>.per_tool` | `false` | Each tool of the group gets its own `max_concurrent` slots |
| `state_path` | `tool_scheduler.json` under the user cache directory | The slot store every process that must respect the limit shares |
| `warn_after_s` | `300` | Warn about a call running this long. `0` disables |
| `warn_every_s` | `60` | Repeat the warning (and the queued note) at this interval |
| `queue_info_after_s` | `60` | Note a call that has waited this long for a slot. `0` disables |

A tool is scheduled by the group that names it, else by the first `"*"` group, else it is not scheduled.

## Semantics

- **Across processes.** The slots are one JSON file under an exclusive `flock`, with one lease per running call recorded by process id. Threads and worker processes share the limit. A lease whose process died is dropped at the next look, so a killed worker never leaks a slot. The limit is per host.
- **Arrival order.** A call joins its bucket's queue and takes a slot only when it is first in line, so a later call never overtakes an earlier one. A waiter that times out, is cancelled or whose process dies leaves the line. The same holds for `llm_scheduler`.
- **Waiting is not running.** The slot is taken before the engine runs the tool, so the tool timeout, the tool budget and the call's own limits see only the run itself.
- **Cancelling** a run ends the wait.

## Alerts

A call running longer than `warn_after_s` is logged at `WARNING` by `mas.library.standard.plugins.infra.tool_scheduler`, then again every `warn_every_s`, and reported as a `control` event (`category: control.tool_scheduler`, `control_kind: stuck`, with `tool_name`, `group`, `elapsed_s`). A call that has waited longer than `queue_info_after_s` is logged at `INFO` and reported with `control_kind: queued`. Nothing is cancelled.

## Events

A scheduled call's `tool_call_end` carries `queue_wait_ms` (time until it got a slot) and `exec_ms` (time from the slot to the return). Calls the scheduler does not cover, and `tool_cache` hits, have neither.

## See also

- [Tool cache reference](tool-cache.md)
- [LLM scheduler](../manifests/llm-scheduler.md)
- [Infra manifests](../manifests/infra.md)
