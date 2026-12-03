<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# on-delegation — start a turn when a call arrives

| Field | Value |
|-------|--------|
| **ID** | `on-delegation` |
| **Type** | `receive_api` |
| **URN** | `mas.receive_api.on-delegation` |
| **Implementation** | `OnDelegation` in `mas.library.standard.plugins.receive_api.on_delegation` |
| **Manifest** | `spec.communication.receive_api: on-delegation` on an Agent (the default; compile writes this binding) |

A delegation or user turn starts the design pattern. A second call waits in the
inbox instead of failing busy. Messages that arrive meanwhile wait and are
concatenated onto the next received message.

| Param | Default | Meaning |
| --- | --- | --- |
| `limit` | `64` | Most messages waiting in the inbox |
| `overflow` | `reject` | `reject`, `drop_oldest`, or `drop_newest` |
| `merge` | `concat` | `concat`, `per_message`, or `latest` |
| `batch_window_s` | `0` | Read together what arrived within this many seconds |
| `when_busy` | `queue` | `queue`, `busy` (raise `PeerBusy`), `inject`, or `drop` |

```yaml
spec:
  design_pattern: react
  communication: {receive_api: on-delegation}
```

[Inbox](../../../../../../../docs/references/inbox.md).
