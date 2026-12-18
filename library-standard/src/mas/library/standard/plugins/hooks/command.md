<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# command — lifecycle hook that runs a command

| Field | Value |
|-------|--------|
| **ID** | `command` |
| **Type** | `lifecycle_hook` |
| **URN** | `mas.lifecycle_hook.command` |
| **Implementation** | `CommandHook` in `mas.library.standard.plugins.hooks.command` |
| **Blocking** | yes by default, so the command finishes before the listener opens; `blocking: false` in a row queues it |
| **Events** | `exposure.opened`, `exposure.closed`, `run.started`, `run.ended` |

Runs a command when an exposure or a run opens or closes. No shell: `argv` is a list, and `{event}`, `{agent_id}`,
`{name}`, `{address}`, `{did}` and `{a2a_url}` in a part are filled in.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: register}
spec:
  hooks:
    - id: register-agent
      plugin: command
      events: [exposure.opened]
      on_error: fail
      params:
        argv: [./register.sh, "{agent_id}", "{a2a_url}"]
```

`env` adds plain variables. `token` (a `{secret: NAME}` reference) is revealed into the variable named by `token_var`
for the child only. The child inherits `ctx.host_env`, never the process environment of the hook. A non-zero exit fails the
hook; the command's output is not kept. The command must tolerate the same event twice. See
[Lifecycle hooks](../../../../../../../docs/references/lifecycle-hooks.md).
