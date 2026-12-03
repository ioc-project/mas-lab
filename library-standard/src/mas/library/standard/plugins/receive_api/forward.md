<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# forward — pass what arrives to another agent

| Field | Value |
|-------|--------|
| **ID** | `forward` |
| **Type** | `receive_api` |
| **URN** | `mas.receive_api.forward` |
| **Implementation** | `Forward` in `mas.library.standard.plugins.receive_api.forward` |
| **Manifest** | `spec.communication.receive_api: {type: forward, params: {to: ...}}` on an Agent |

A dispatcher without a model: the agent runs no turn for what it receives and hands it to the agent `to`. The
sender stays the original sender, and the caller of a task gets the answer of that agent. A message is passed on at
most 8 times, so two agents forwarding to each other end in an error instead of a loop.

| Param | Default | Meaning |
| --- | --- | --- |
| `to` | required | The agent that receives what arrives |
| `intents` | all | Forward only these intents (`task`, `inform`, `publish`, ...); the others follow on-delegation |

```yaml
spec:
  communication:
    receive_api:
      type: forward
      params: {to: writer, intents: [task]}
```

[Inbox](../../../../../../../docs/references/inbox.md).
