<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# command — secret store read through a command

| Field | Value |
|-------|--------|
| **ID** | `command` |
| **Type** | `secret_store` |
| **URN** | `mas.secret_store.command` |
| **Implementation** | `CommandSecretStore` in `mas.library.standard.plugins.secrets.command_store` |
| **Default** | no |

The value of a secret is the standard output of a command. In the workspace file:

```yaml
secrets:
  store: command
  argv: [shadictl, get-secret, --key, "ioc-join/agent_keys/{name}/{key}"]
```

`{name}` and `{key}` are the ref's name and key (`{secret: mas-lab-peer, key: private}` reads
`ioc-join/agent_keys/mas-lab-peer/private`). The command runs without a shell, so a name can not add an argument.
A failing or silent command is a missing secret; its error text is not kept. See
[Secrets](../../../../../../../docs/references/secrets.md).
