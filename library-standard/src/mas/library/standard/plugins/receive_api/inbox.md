<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# inbox — start a turn when a message is waiting

| Field | Value |
|-------|--------|
| **ID** | `inbox` |
| **Type** | `receive_api` |
| **URN** | `mas.receive_api.inbox` |
| **Implementation** | `Inbox` in `mas.library.standard.plugins.receive_api.inbox` |
| **Manifest** | `spec.communication.receive_api: {type: inbox, params: {...}}` on an Agent |

A waiting message starts a turn. The agent worker wakes on enqueue, takes a
batch, runs one turn, and loops until the inbox is empty.

| Param | Default | Meaning |
| --- | --- | --- |
| `limit` | `64` | Most messages waiting in the inbox |
| `overflow` | `reject` | `reject`, `drop_oldest`, or `drop_newest` |
| `merge` | `concat` | `concat`, `per_message`, or `latest` |
| `batch_window_s` | `0` | Read together what arrived within this many seconds |
| `when_busy` | `queue` | `queue`, `busy` (raise `PeerBusy`), `inject`, or `drop` |

```yaml
spec:
  communication:
    receive_api:
      type: inbox
      params: {merge: concat, limit: 64, when_busy: queue}
```

[Inbox](../../../../../../../docs/references/inbox.md).
