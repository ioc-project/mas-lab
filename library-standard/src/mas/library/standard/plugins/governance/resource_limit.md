<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# resource_limit — GovernancePlugin

| Field | Value |
|-------|--------|
| **ID** | `resource_limit@v1` |
| **Alias** | `resource_limit` |
| **Kind** | governance |
| **URN** | `mas.gov.resource_limit` |
| **Implementation** | `ResourceLimitPlugin` in `mas.library.standard.plugins.governance.resource_limit` |
| **Manifest keys** | Control `spec.governance` |

Stops a run whose process has used more memory or CPU time than the spec allows. Every field left unset has no
limit, so a Control that does not name the plugin changes nothing.

| Field | Type | Default | Description |
|---|---|---|---|
| `max_rss_mb` | number > 0 | unset | Peak memory, in MB, of the lab process or of any child process it started. |
| `max_cpu_s` | number > 0 | unset | CPU seconds (user plus system) of the lab process and its ended children since the plugin was created. |
| `tool_max_cpu_s` | number > 0 | unset | CPU limit of the subprocess of a skill script. |
| `tool_max_memory_mb` | number > 0 | unset | Address-space limit of the subprocess of a skill script. |

The numbers come from the operating system through a `resource_probe` plugin (`standard` reads
`resource.getrusage`; nothing to install). They are checked when the run is about to make an LLM call or a tool call, so one
long call can pass a limit before it is noticed. A run over a limit ends with `TERMINATE`, and the reason starts
with the typed prefix `resource-limit:rss` or `resource-limit:cpu`. A peak does not go down: a process that runs
several runs counts the largest. Where the OS reports nothing (Windows), the limit cannot be checked and the run
goes on.

`tool_max_cpu_s` and `tool_max_memory_mb` go to the skill script sandbox (`setrlimit` before the script starts).
They can lower its fixed limits (60 s of CPU, 512 MB of address space), never raise them, and they bind only the
session whose spec holds them. Memory is enforced where the OS enforces address-space limits (Linux); macOS accepts the call and does not
enforce it.

```yaml
apiVersion: control/v1
kind: Control
metadata: {name: sanity-limits}
spec:
  governance:
    - resource_limit: {max_rss_mb: 4096, max_cpu_s: 900, tool_max_cpu_s: 20, tool_max_memory_mb: 256}
```

To choose the numbers, measure first: the run's peak memory and CPU time are in its trace, see
[Resource limits](../../../../../../../docs/references/hardening.md#resource-limits).
