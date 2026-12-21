<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Execution control and observability contracts

`ControlContract` is the pluggable execution control plane. This page is for contributors who pause, steer or record agent runs.

```python
from mas.runtime.contracts.control import ControlContract


def interrupt_for_review(control: ControlContract, session_id: str):
    control.pause(session_id, reason="Human approval required")
```

## ControlContract

Purpose: pause or resume a session, inject steering, snapshot and navigate
checkpoints, and send inbound user turns (`send_message` is a peer protocol's send).

| Method | Notes |
| --- | --- |
| `pause(session_id, reason=...)` | Temporary halt |
| `resume(session_id)` | Resume paused session |
| `send_message(session_id, text=...)` | Inbound user turn |
| `steer(session_id, text=..., mode=...)` | Mid-flight steering |
| `inspect(session_id)` / `inspect_context(session_id)` | Snapshot views |
| `snapshot` / `persist` / `list_checkpoints` / `navigate` | Checkpoint walk |
| `cancel_inflight(session_id)` | Drop the in-flight generation |

Import from `mas.runtime.contracts.control`, not `mas.runtime.contracts`.

## Interaction

```text
ControlContract.pause()
  -> runtime pauses at a safe boundary
  -> an observability event records the intervention

ControlContract.steer()
  -> runtime applies the directive before the next LLM step
  -> an observability event records the steering event
```
