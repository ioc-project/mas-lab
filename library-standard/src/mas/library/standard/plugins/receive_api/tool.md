<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# tool — the model reads the inbox

| Field | Value |
|-------|--------|
| **ID** | `tool` |
| **Type** | `receive_api` |
| **URN** | `mas.receive_api.tool` |
| **Implementation** | `Tool` in `mas.library.standard.plugins.receive_api.tool` |
| **Manifest** | `spec.communication.receive_api: tool` on an Agent |

This plugin never starts a turn. The model gets `read_inbox(n)` and
`peek_inbox()` and reads when it chooses. `post` and `reply` are the same tools
as with `inbox` and `hybrid` (not offered with `on-delegation`), limited to declared groups. `when_busy` is
`queue` only: a waiting message must stay in the inbox for the model to read.

```yaml
spec:
  communication: {receive_api: tool}
```

[Inbox](../../../../../../../docs/references/inbox.md).
