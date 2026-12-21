<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Runtime engine manifests (`kind: RuntimeEngine`)

A **RuntimeEngine** manifest sets kernel and LLM engine tuning for a whole deployment.
It covers queue depth, the dispatch step budget, streaming, parallel tool calls, and the LLM response cache policy (read and write flags).
Write one to change these settings for every agent, for example to cap a runaway dispatch loop in CI.

A RuntimeEngine does not configure LLM endpoints.
Declare endpoints with workspace `infra_refs` such as `standard:openai`; see [Infrastructure manifests](infra.md).

```yaml
apiVersion: infra/v1
kind: RuntimeEngine
metadata:
  name: ci-runtime
spec:
  engine:
    queue_depth: 64
    max_auto_steps: 256
  stream: false
  isolation: process   # lab jobs run in child processes
  cache:
    read: true
    write: true
```

Agent and MAS manifests cannot reference a runtime engine: they have no `runtime_refs`.

The same `spec` body can be written inline as `runtime:` in `config.yaml`, with no file: `runtime: {isolation: process}`.
It is merged after the `runtime_refs` files (it wins over them) and before `--runtime-ref` (which wins over it).
`--override workspace:runtime.isolation=process` changes one value for one run.
The schema is [`runtime-engine.schema.yaml`](../schemas/runtime/fragments/runtime-engine.schema.yaml), the `spec` of an `apiVersion: infra/v1`, `kind: RuntimeEngine` document.
The loader rejects unknown keys.

The bundled ref `standard:runtime-default` (from `library-standard`) sets `queue_depth: 32`, `stream: false`, and no dispatch cap.
To cap the loop, use one of two options:

- Set `design_pattern.params.max_steps` (for example `512`) in the agent, or `max_steps` in a RuntimeEngine manifest.
- Set `spec.engine.max_auto_steps` on a RuntimeEngine that you pass with `--runtime-ref`.

For offline CI, replay responses recorded against a live provider with [llm_cache](llm-cache.md).

## Fields

| Field | Default | Effect |
|-------|---------|--------|
| `engine.queue_depth` | `32` | How many engine calls are staged before they run (integer >= 1). A larger batch runs in chunks of this size, in order |
| `engine.max_auto_steps` | `null` (no cap) | Dispatch-loop step cap; stops a runaway loop |
| `engine.timeout` | none (no limit) | Seconds one tool call of a provider tool (local or MCP) may take. Past it the call is cancelled and answered with an error result (`tool 'x' timed out after N s`) that the model reads. A tool's own `timeout_seconds` (or `get_timeout_seconds()`) is advertised only, unless `engine.enforce_tool_timeouts: true`: then the smaller of the two bounds each call to a local tool (MCP tools are not bounded by the hint). A `TimeoutError` the tool raises itself is the tool's own error, not `TOOL_TIMEOUT`. `0` or null is no limit. Delegations and system-plugin tools are not bounded. A sync tool in a worker thread cannot be stopped: its thread finishes alone and its result is dropped, and its `tool_concurrency` slot is freed at once, so the limit counts calls being awaited, not threads still running |
| `engine.machine_events` | `false` | `true` (every machine) or a list of machine names: each step a machine takes from its spec is an event `machine_step` (machine, input, control variables before and after, output, accepted, cause), value-free, through the run's event stream into `events.jsonl` and the trace exporters. Each row of the kernel's own table that fires is a step too (machine `kernel`: `row`, `reads`, `version`, `instance`, `cause`; none for a step a plugin takes inside itself) |
| `engine.api_debug` | `false` | `true` checks a plugin's declared APIs again on every call and that a refusal leaves the state behind unchanged |
| `engine.require_proofs` | `off` | What a kernel does with a machine table nobody has checked: `off` (nothing), `warn` (log it), `refuse` (do not start). A table is `proven` or `bounded` when a certificate `<machine>.proof.json` beside it carries the table's digest and a signature of a trusted key (`trusted-keys.yaml` in the MAS config directory); `unproven`, `changed` and `invalid` are the other states. The state of each table is in the `machines_loaded` event |
| `engine.require_core_machines` | `false` | `true` makes `mas-ctl verify` fail an agent that does not bring every core machine of the runtime (`activation`, `host_flow`, `timer_inbox`, `dp_scheduler`) or whose machine is not certified. It only changes what `verify` reports: the kernel does not read it |
| `engine.enforce_tool_timeouts` | `false` | `true` also enforces a local tool's own `timeout_seconds` hint (the smaller bound wins) |
| `engine.tool_worker` | `thread` | Where sync plugin tools run when a batch overlaps: `thread` or `inline`. Placement only: same context, same results, same order. An async `on_execute_tool` / `execute` (or `on_aexecute_tool`) never uses it; it runs on the event loop. Each sync tool class is logged once (warning under `inline`) |
| `engine.tool_concurrency` | none | How many sync plugin tools run at once. No cap other than the batch size |
| `engine.sync_threads` | 1 | Worker threads shared by sync plugins other than tools (an LLM provider, a link or a layer that only implements the sync method) |
| `cache.enabled` | none | `false` turns cache read and write off, even when a flag asks for them |
| `cache.read` / `cache.write` | `false` / `false` | Turn the `llm_cache` infra step on for this deployment |
| `stream` | `false` | Stream LLM responses |
| `isolation` | `thread` | How the lab controller runs a job: `thread` (in a thread of the daemon) or `process` (in a child process of its own). A job with its own working directory always runs in a process. `mas-lab benchmark run --isolation` changes it for one run. Any other value is refused. Without a RuntimeEngine a lab runs in a thread |
| `parallel` | none | Overrides the design pattern's `parallel_tool_calls` for agents on this deployment. `false` runs every call of a reply one at a time, in order, then asks the model once. |

These flags do not cache anything themselves. When `cache.read` or `cache.write` is on and the infra has no `llm_cache` step, `mas-ctl` inserts one. It stores responses in `$XDG_CACHE_HOME/mas/llm_cache.json` (default `~/.cache/mas/llm_cache.json`; `cache_dir` in the user `config.yaml` moves it).
An `llm_cache` step already in the infra keeps its own `params`, except that `cache.enabled: false` turns its read and write off.
See [LLM cache: Overview](llm-cache.md#overview).

## How refs are resolved

`runtime_refs` works like `infra_refs`, but it resolves `RuntimeEngine` manifests.
The runtime reads it only from deployment config, never from agent, MAS, overlay, or flavour manifests.

| Source | Infra (`infra_refs`) | Runtime (`runtime_refs`) |
|--------|----------------------|---------------------------|
| CLI | `--infra-ref` | `--runtime-ref` (`mas-ctl chat`, `tui`, `compose`) |
| Workspace | `config.yaml` -> `infra_refs` | `config.yaml` -> `runtime_refs` |
| Env override of workspace list | `MAS_INFRA_REFS` | `MAS_RUNTIME_REFS` (comma- or space-separated) |
| User default | `default_infra` in `~/.config/mas/config.yaml` | `default_runtime` in same file |
| Search dirs | workspace root, `infra/`, `config/infra/`, anchor, `~/.config/mas/infra/` | workspace root, `runtime/`, `config/runtime/`, anchor, `~/.config/mas/runtime/` |

Refs merge in the order workspace, user default, CLI, without duplicates.
The user default applies only when the workspace lists no refs.
When several RuntimeEngine manifests merge, later ones win per key.
The `cache` block merges key by key.

A workspace file lists both kinds of ref (see `library-samples/sample-workspace/config.yaml`):

```yaml
infra_refs:
  - standard:openai
runtime_refs:
  - standard:runtime-default   # optional; omit for package defaults only
```

Omit `runtime_refs` to use the package kernel, cache, and stream defaults.
The loader rejects a `RuntimeEngine` listed in `infra_refs`.
List it in `runtime_refs` or pass it with `--runtime-ref`.

## Precedence

The loader builds `KernelConfig` (the kernel's resolved settings) and the LLM cache and stream behaviour in layers.
Later layers win:

1. Package defaults: `DEFAULT_ENGINE_QUEUE_DEPTH = 32`, no step cap, cache read and write off, streaming off.
2. Env vars `MAS_LLM_CACHE_READ`, `MAS_LLM_CACHE_WRITE`, `MAS_LLM_STREAM`. They apply only to keys that no RuntimeEngine manifest sets.
3. Merged `RuntimeEngine` manifests from the resolution table above.
4. CLI flags on `mas-ctl chat`: `--cache-read/--no-cache-read`, `--cache-write/--no-cache-write`, `--stream/--no-stream`.

## See also

- [Infrastructure manifests](infra.md): LLM proxy and middleware (`infra_refs`)
- [user-config.md](../user-config.md): workspace and XDG layout
- [LLM cache](llm-cache.md): cache middleware versus cache policy
- [Execution tuning](execution.md): fields removed from Agent manifests
- [LLM cache reference: One cache](../references/llm-cache.md#one-cache)
