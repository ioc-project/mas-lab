<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# release — may this reply, or this message, leave?

| Field | Value |
|-------|--------|
| **ID** | `release` |
| **Type** | `layer` |
| **URN** | `mas.layer.release` |
| **Implementation** | `ReleaseLayer` in `mas.library.standard.plugins.release.layer` |
| **Parameters** | `policy`: `{plugin, params}` of a `release_policy` plugin; `timeout`: seconds for each decision (default 30) |

```yaml
- type: release
  params:
    policy: {plugin: deny-pattern, params: {deny: ["salary"]}}
```

For a request a caller sent, the layer calls the handler and asks the policy about the reply. For a message this side
sends on its own (a push), it asks about what is about to leave. A refusal raises `ReleaseRefused` and nothing leaves.
Sits above the identity layer, so the policy sees the verified recipient. Leave the row out and nothing is asked. See
[Release](../../../../../../../docs/references/release.md).
