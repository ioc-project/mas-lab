<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# remote-hook — run a lifecycle hook on another process or host

| Field | Value |
|-------|--------|
| **ID** | `remote-hook` |
| **Type** | `lifecycle_hook` |
| **URN** | `mas.lifecycle_hook.remote-hook` |
| **Implementation** | `RemoteHook` in `library_ioa.plugins.remote_call.hook` |
| **Parameters** | `url` (required: `https://...`, `http://` on loopback, or `local://name`), `headers` (a credential header is a `{secret: NAME}` reference), `timeout` |
| **Blocking** | yes (a row may say `blocking: false`) |
| **Events** | all six |

Sends each event as one JSON request over the `remote-call` layer and a transport picked by the scheme of `url`. A
blocking row hears `agent.opened` and `run.started` as `prepare`, then `commit` or `abort`; every other event is a
`notify` whose answer is not read. See [Lifecycle hooks](../../../../../../docs/references/lifecycle-hooks.md), section 9,
for the wire and the deadlines.
