<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# hybrid — on-delegation plus a filtered wake

| Field | Value |
|-------|--------|
| **ID** | `hybrid` |
| **Type** | `receive_api` |
| **URN** | `mas.receive_api.hybrid` |
| **Implementation** | `Hybrid` in `mas.library.standard.plugins.receive_api.hybrid` |
| **Manifest** | `spec.communication.receive_api: {type: hybrid, params: {...}}` on an Agent |

A delegation starts a turn, and so does a queued message that matches `channel`,
`intent`, or a named field.

| Param | Default | Meaning |
| --- | --- | --- |
| `channel` | empty | Wake on this group name |
| `intent` | empty | Wake on this intent |
| `field` | empty | Wake when this field is present |
| `limit` | `64` | Most messages waiting in the inbox |
| `overflow` | `reject` | `reject`, `drop_oldest`, or `drop_newest` |
| `merge` | `concat` | `concat`, `per_message`, or `latest` |
| `when_busy` | `queue` | `queue`, `busy`, `inject`, or `drop` |

```yaml
spec:
  communication:
    receive_api:
      type: hybrid
      params: {channel: alerts, intent: inform}
```

[Inbox](../../../../../../../docs/references/inbox.md).
