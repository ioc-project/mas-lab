<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Choose or write a sandbox

An **execute sandbox** runs a tool body after governance said ALLOW. Where it runs and what it may touch is a runtime
fact, so it is declared like the other runtime facts: a **`Sandbox` infra row** (`apiVersion: infra/v1`) that a
Flavour binds to agents. The Agent and MAS manifests say nothing about it (an `execute_sandbox` key in an Agent is
refused by `mas-ctl validate`). With no row bound, a tool body runs in the lab process with the rights of its user.

```yaml
# infra/jail.yaml
apiVersion: infra/v1
kind: Sandbox
metadata: {name: jail}
spec:
  plugin: confined            # confined | workdir | none
  root: ./sandbox             # the body's working directory; relative to this file's folder
  params:                     # the options of the plugin, checked by `mas-ctl validate`
    timeout_s: 30             # kill the body after 30 s
    deny_network: true        # the kernel refuses every connection
    deny_signals: true        # the kernel refuses signals to other processes
    deny_read: [~/.ssh, ./vault]
```

```yaml
# flavour: every agent runs its tool bodies in the row `jail`; `ops` in a tighter one
spec:
  bind:
    sandbox: jail
    agents:
      ops: {sandbox: tight}
```

`workdir` sets the working directory and the environment and confines nothing; it takes no `params`. `confined` makes
the operating system refuse a write outside `root` (Seatbelt on macOS, Landlock on Linux), and the options add what
you ask for. An option the host cannot enforce fails when the session starts. It is never ignored, and the body never
runs less confined than the row says. See [hardening](../references/hardening.md#the-confined-sandbox) for what
`confined` does and does not do.

## Use a policy file in a standard format

A row can point at a policy file instead of writing the options again. The file's format is a `sandbox_policy` plugin,
named by `type`:

```yaml
spec:
  plugin: confined
  policy: {type: srt, ref: ./policies/srt-settings.json}   # a relative ref starts at this file's folder
```

| `type` | The file | What `confined` takes from it |
| --- | --- | --- |
| `native` | The options of `confined` as a YAML or JSON map (`timeout_s`, `max_memory_bytes`, `deny_network`, `deny_signals`, `deny_read`) | all of it |
| `srt` | The settings file of Anthropic's [sandbox-runtime](https://github.com/anthropic-experimental/sandbox-runtime) | `network.allowedDomains: []` (no network), `filesystem.denyRead` |
| `oci` | The `config.json` of an OCI runtime bundle | a network namespace with no `path` (no network), `linux.resources.memory.limit` and `RLIMIT_AS`, `linux.maskedPaths` |

A file often asks for more than a process sandbox here enforces: a domain allow-list, extra writable folders,
seccomp, mounts, read-only paths. The row is then **refused when the session starts**, and the error lists each thing
the file asks for that `confined` cannot do. It is never run with less than the file says. Setting the same option in
`params` and in the file is refused too: one place says what the sandbox does.

## Interface

```python
class MySandbox:
    name = "my_sandbox"
    confines_writes = True        # what it promises; say nothing it does not do
    confines_network = False      # optional promises, read with getattr(sandbox, flag, False):
    confines_processes = False    #   confines_network, confines_processes (signals), confines_reads (+ denied_reads)

    def __init__(self, root, *, timeout_s=None): ...
    def run(self, fn, *, tool_name=""): ...
    async def arun(self, fn, *, tool_name=""): ...
```

A sandbox declares a promise only when it keeps it. `mas-ctl verify --plugin NAME` holds a sandbox to the checks of the
promises it declares and to the ones every sandbox owes (the result and the exception come back, the host's directory
and environment are restored, two calls do not see each other). Register it in a library's `library.yaml` with
`type: execute_sandbox`, and give a plugin that takes options a schema fragment like
`docs/schemas/runtime/fragments/execute-sandbox-confined-params.schema.yaml`.

A new policy format is a plugin of kind `sandbox_policy`:

```python
class MyPolicy:
    name = "my_format"
    def load(self, path) -> SandboxPolicy: ...   # a pure read; what the file asks for and cannot be done goes in `unsupported`
```

`mas-ctl verify --plugin NAME --kind sandbox_policy` holds it to SB-01 to SB-08 on a sample file you give the kit.
