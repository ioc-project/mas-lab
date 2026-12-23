<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A model that repeats the same tool call is steered, then stopped, by a layer: `tool_loop_guard` (`for: [tool]`, off unless declared, outside `tool_cache` so a cached call still counts). At `repeat_threshold` identical calls (default 3) the tool result carries a note; at `stop_after` (default 5) the call is refused and the turn ends with `TOOL_LOOP_DETECTED`. `window` counts identical calls among the last N (a model that alternates between two failing calls), `ignore_args` leaves labelling arguments out of the comparison. See [Tool loop guard](docs/references/tool-loop-guard.md).
