<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Tool loop guard reference

**Packages:** `library-standard/` (`ToolLoopGuardLayer`, `type: layer`) · **Schema:** [`infra-tool-loop-guard-params.schema.yaml`](../schemas/runtime/fragments/infra-tool-loop-guard-params.schema.yaml) · **Layer id:** `tool_loop_guard`

The `tool_loop_guard` layer stops a model that calls the same tool with the same arguments again and again within one turn.
Example: a model asks `search {"q": "disk full"}` and gets `[]`; it asks again, and again. The guard first tells the model it already has that answer, then refuses the call and ends the turn.

It is off unless declared. It counts the calls the model makes, so put it outside `tool_cache` (it has the higher priority, 120 against 100): a call the cache answers is still a repeat.

## Manifest

```yaml
apiVersion: infra/v1
kind: InfraMiddleware
metadata:
  name: tool-loop-guard
spec:
  layer: tool_loop_guard
  for: [tool]
  params:
    repeat_threshold: 3     # the 3rd identical call gets a note
    stop_after: 5           # the 5th identical call is refused and the turn ends
    # window: 10            # count identical calls among the last 10, not only in a row
    # ignore_args: [label]  # arguments that do not make two calls different
```

| Param | Default | Meaning |
| --- | --- | --- |
| `repeat_threshold` | `3` | From this many identical calls, the tool result carries a note. `0` turns the note off |
| `stop_after` | `5` | From this many identical calls, the call is refused and the turn ends. `0` turns it off |
| `window` | `0` | `0` counts identical calls in a row. `N` counts identical calls among the last `N`, so a model that alternates between two failing calls is caught too |
| `ignore_args` | none | Top-level argument names left out of the comparison (a label the model changes while it repeats the call) |

## What it does, step by step

1. **Note.** At `repeat_threshold` identical calls, the guard appends a note to the tool result: the model already called this tool with these arguments, here is the result, use it or choose another action. The note is part of the result text, so call/result pairing and chat templates stay valid. The tool still runs.
2. **End of the turn.** At `stop_after` identical calls, and for every further identical call, the call is refused: it does not run and the turn ends with the code `TOOL_LOOP_DETECTED` (failure class `application`).

A different tool or different arguments resets the count (unless `window` is set).

## Events

Each step is a `control` event with `category: control.loop_guard` and `control_kind` `steer` or `abort`, with `tool_name` and `repeats`.

## See also

- [Tool cache reference](tool-cache.md)
- [Infra manifests](../manifests/infra.md)
