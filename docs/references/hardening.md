<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Hardening for production

MAS Lab sets no limit of its own, so a first experiment is never cut by a limit its author has not met yet. The cost:
a run that loops spends tokens until you stop it. Hardening closes that gap without a second mechanism. It is not a
mode and nothing checks it: it is a **Flavour, a Control and an overlay that write the limits into the spec**. MAS Lab
then enforces what the spec says, the same way it enforces everything else.

## What `--flavour prod-hardened` gives you

The bundled `prod` Flavour sets only `require_usage` (every agent needs a bind chain or an agent-keyed Application
row). `prod-hardened` is `prod` plus the `with-hardened` Control on every agent:

| Guard | Where it is written |
| --- | --- |
| At most 50 model calls and 100 tool calls per run | `budget` in `controls/with-hardened.yaml` |
| A tool the agent did not declare is refused | `gov_no_undeclared_tool` in the same Control |
| A `send` to a peer the agent does not list is refused | `gov_no_undeclared_peer` in the same Control |
| A skill may call only the tools its `allowed-tools` list names, while it is active | `gov_skill_allowed_tools` in the same Control, an `optional: true` row: skipped when library-skills is not installed ([Control](../manifests/control.md#optional-plugins)) |
| A transient or unavailable engine error is retried, a fatal one stops | `retry_on_error` in the same Control |

Change a value for one agent with `settings` on the Control row, or write your own Control file
([control.md](../manifests/control.md)).

## The levers

Every hardening lever, beyond the guards `prod-hardened` turns on. Each of these is unset by default. Set it where it belongs: in the agent manifest, the infra manifest or the runtime
configuration, or in an overlay you write, apply with `-o` and keep next to the deployment, so the production values
live in one reviewable file. The table says which.

| Limit | Where | Unset means |
| --- | --- | --- |
| Model and tool calls per run | `budget` (`max_llm_calls`, `max_tool_calls`) in a Control | no ceiling |
| Subagents | `max_spawns`, `max_depth` on the `subagents` grant in `system_plugins` | no cap once granted; no grant, no subagent |
| Automatic backtracks | `max_backtracks_per_session` in `governance.backtrack` | no cap; no `backtrack` policy, no backtrack |
| Dispatch steps | `max_steps` of the `react` or `state_machine` `design_pattern` | no cap |
| Run time (lab) | `executor.timeout` in the experiment | no limit |
| Wait for an inbox or a busy agent | `mas_ctl.drain_timeout` in `config.yaml`, or `executor.timeout` in a lab | no limit |
| Tool call | `timeout_seconds` on a tool, `engine.timeout`; `timeout` on an MCP tool server | no limit of its own. A local call past it is cancelled and answered with an error row (`tool 'x' timed out after N s`); the smaller of the two applies. A sync tool in a worker thread cannot be stopped: its thread finishes and its result is dropped |
| Tokens and cost per run | `budget` `max_tokens`, `max_cost_usd` in a Control | no ceiling. Summed from the usage the model calls reported; the next LLM call after the limit is refused (`budget exceeded: N of M tokens used`). Cost needs a known price (catalog or `models.generation.pricing`) |
| Wall-clock of the whole session | `budget` `max_session_s` in a Control | no limit. Checked at each LLM or tool call; past it every call is refused and the run ends with `session-limit:time`. A call in flight is not interrupted |
| Peak memory and CPU time of the run | `resource_limit` `max_rss_mb`, `max_cpu_s` in a Control | no limit. Checked before each LLM and tool call; the run ends with `resource-limit:rss` or `resource-limit:cpu` |
| Memory and CPU of a skill script | `resource_limit` `tool_max_memory_mb`, `tool_max_cpu_s` | the fixed 512 MiB and 60 s. These values lower them, never raise them. Memory is address space: enforced on Linux, accepted and not enforced on macOS |
| Trace size on disk | `traces.max_bytes` in `config.yaml` ([traces.md](traces.md)) | no cap. The file gets one `trace_truncated` record (`reason: trace_max_bytes`) and no more; the run goes on |
| Where a tool body may write | a `kind: Sandbox` infra row (`plugin: confined`, with `params` or a `policy` file) that the Flavour binds with `bind.sandbox` ([sandbox.md](../manifests/sandbox.md)) | no sandbox: a tool body runs in the lab process with its rights. `confined` makes the kernel refuse a write outside the root (an absolute path, `..`, a symlink): Seatbelt on macOS, Landlock on Linux (5.13+). With no backend the session fails to start and never runs unconfined. `workdir` only sets the directory and confines nothing |
| Hosts a tool call may reach | `gov_egress_allowlist` with `allowed_hosts` in a Control | any host |

A production overlay for an agent that spawns subagents and reasons with `react` looks like this. The list of
`system_plugins` is replaced as a whole, so restate the grant:

```yaml
apiVersion: mas/v1
kind: Overlay
metadata: {name: desk-limits}
spec:
  target: {kind: Agent}
  patch:
    design_pattern:
      params: {max_steps: 12}
    system_plugins:
      - subagents:
          templates: [{id: researcher, ref: ./researcher.yaml}]
          max_spawns: 4
          max_depth: 2
```

`overlays/desk-limits.yaml` is a file you write; the name is yours.

```bash
mas-ctl chat agent.yaml --flavour prod-hardened -o overlays/desk-limits.yaml
mas-ctl compile agent.yaml -o overlays/desk-limits.yaml    # shows every value above, resolved
```

`mas-ctl compile` writes every limit that is set and omits the ones that are not, so a compiled file never hides one.

## Egress allow-list

`gov_egress_allowlist` blocks a tool call whose arguments carry an `http(s)` or `ws(s)` url to a host that is not on
`allowed_hosts`. Declare it in a Control and attach it like `with-hardened`
([card](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/egress-allowlist.md)):

```yaml
apiVersion: control/v1
kind: Control
metadata: {name: desk-egress}
spec:
  governance:
    - gov_egress_allowlist:
        allowed_hosts: [api.example.com, "*.internal.example.com"]
```

## Sampling

The temperature a spec sets is sent on every model call. `mas-ctl compile` writes the value a run will use
(`temperature`, with `context_window`, `max_tokens`, `on_truncation`) in each model row that names a model.

## Resource limits

### Measure a run

```bash
mas-ctl chat agent.yaml --run-dir runs/hello -q "hello"         # writes runs/hello/traces/events.jsonl
mas-ctl trace dump traces/events.jsonl                           # plain JSON lines, pipe to jq
mas-lab telemetry show traces/events.jsonl --filter tool_call    # summary of the log
```

What the log holds ([observability.md](../cli/observability.md)): `llm_call_end` carries `tokens_used`
(prompt, completion, total) and `latency_ms`; `tool_call_end` carries `latency_ms`; `execution_start` and
`execution_end` give the wall-clock of an agent invocation; counting `llm_call_start` and `tool_call_start` gives
the calls.

The log also holds the peak memory and CPU time of the run when `MAS_SYS_STATS=1` is set in the host environment (the numbers are process-wide peaks since the process started, not per run). At its end the run then writes one `sys_stats` record whose
`stats` has `rss_peak_mb` and `cpu_s` (the lab process) and `children_rss_peak_mb` and `children_cpu_s` (the
child processes it started: skill script subprocesses and other tool bodies that ended). `mas-lab telemetry show
events.jsonl` prints the maximum of each under "Resources", so the maximum consumption of a run is one command.

```bash
mas-lab telemetry show traces/events.jsonl --filter sys_stats --format json     # the raw record
```

The numbers come from the operating system through the standard `resource` module (nothing to install), so they
are absent on Windows. Peak memory is the largest the process has had, not a reading at the end: a process that
runs several runs (a benchmark worker with many items) reports the largest of them. A child still running when
the record is written is not counted yet.

For a benchmark, the pipeline steps `extract_trace_stats` (one row per run: `duration_s`, `n_llm_calls`,
`n_tool_calls`, `prompt_tokens`, `completion_tokens`, `total_tokens`) and `extract_mealy_stats` (per agent:
`execution_ms`, `llm_total_ms`, `tool_total_ms`, counts) write CSV files under `results/`. Take the maximum
of a column over every scenario, item and run.

### Recipe: measure, then set the limit above the maximum

1. Run the real workload (or the benchmark) with events on, several runs per item.
2. Read the maximum of each quantity: LLM calls, tool calls, total tokens, `duration_s`, the longest `llm_call_end.latency_ms`, and the peak memory and CPU time from `sys_stats` (`mas-lab telemetry show`).
3. Set each limit to a margin above that maximum (for example twice the observed maximum for call counts and `max_s`, and the longest observed latency plus slack for timeouts). A limit at the maximum fails the first unlucky run; far above it protects nothing.
4. Re-run: a limit that triggers shows as `budget exceeded`, `session-limit:time` or a `round_limit`/`deadline` failure in the log, and a timed-out tool as `timed out after N s` in its result row. Revisit after any change of model, prompt or tools.

### Gaps: limits that do not exist

- Memory and CPU limits are checked between calls, not continuously: one long LLM or tool call can pass `max_rss_mb` or `max_cpu_s` before the run is stopped. There is no limit on the memory or CPU of a tool body other than a skill script (an in-process tool shares the lab's numbers), and the child numbers count only children that have ended. Windows has no `resource` module: nothing is recorded or checked there.
- Tool isolation is write confinement by default. A `Sandbox` row with `plugin: confined` stops a tool body from writing outside its root (macOS Seatbelt, Linux Landlock); it confines reads only under the paths of `deny_read`, and the network, signals to other processes, time and memory only through options (`deny_network`, `deny_signals`, `timeout_s` and, on Linux, `max_memory_bytes`), which the row gives as `params` or reads from a policy file (`native`, `srt` or `oci` format). It is not a container. `workdir` confines nothing. Without a bound `Sandbox` row, a tool body runs in the lab process with its rights. No bubblewrap or container plugin exists.
- The token limit sees only usage a provider reports and only the model calls that reach the reply path: the history summarizer's tokens are not added. The summarizer's own call is kept inside its model's context: `max_input_tokens` sets the cap, and unset it is worked out from the summary model's window when the catalog knows it. Each trim leaves a `limit_applied` record, and `on_overflow: error` stops instead (see [context management](context-management.md)). A `max_session_s` or tool timeout bounds nothing while the process waits inside a call that has no timeout of its own: keep `proxy.timeout` and MCP `timeout` set. `control.budget` of an Agent spec stays unread; use the plugin.
- The trace cap truncates the trace, it does not stop the run, and it covers `events.jsonl` only. The conversation archive (opt-in, `mas_ctl.archive.enabled`) has its own cap, `mas_ctl.archive.max_bytes`: a chunk that would take the archive folder past it is not written and stays in memory, one warning is logged, a `limit_applied` record is written for each such chunk, and the run goes on (`mas_ctl.archive.on_overflow: error` stops with an `ArchiveFull` error instead). Other files a run writes have no cap. The kernel-limits contract checks both caps (KL-04, KL-07).
## The confined sandbox

`confined` is a first sandbox for running skill scripts and tool bodies you do not fully trust, in the spirit of a
`chroot`: it changes where the body may write and nothing else. The operating system, not the plugin, refuses the write,
so a body that tries an absolute path, `..` or a symlink gets `PermissionError` and the host's files stay as they were.

| It does | It does not |
| --- | --- |
| Refuse writes outside `root` (the body's working directory, with `root/.tmp` as its temporary directory) | Confine **reads**: the body reads any file the host user can read |
| Run the body in a child process, so a crash or a leak of memory state stays there | Confine the network or signals, unless you ask (`deny_network`, `deny_signals`; macOS tested) |
| Kill a body after `timeout_s`, and cap its address space with `max_memory_bytes` on Linux | Isolate the kernel's attack surface: it is not a container or a virtual machine |
| Refuse to exist where there is no backend, instead of running unconfined | Run on Windows |

| Platform | Backend | Status |
| --- | --- | --- |
| macOS | Seatbelt | Tested: `mas-ctl verify --plugin confined` with `--params '{"timeout_s": 1, "deny_network": true, "deny_signals": true}'` holds 13 of 13 invariants; with `"deny_read": ["<an existing directory>"]` too, 14 of 14. |
| Linux 5.13+ | Landlock | **Verified on one kernel.** The write confinement, `deny_read`, `deny_network` and `deny_signals` were run against a real Linux 6.12.122 kernel (aarch64, Landlock ABI 6, Alpine `linux-virt`, booted in QEMU): 13 of 13 checks hold, including the refusal of a write, a read, a listing, a connection and a signal. Not run: other kernels (ABI 1 to 5 are covered by scripted system calls and the refusal of an option an old kernel cannot enforce) and x86_64. A GitHub Linux runner runs the tests too, and they fail there if it offers no backend. |

```bash
mas-ctl verify --plugin confined                                            # every contract it implements; network, signals, reads and limits skip: it promises none by default
mas-ctl verify --plugin confined --params '{"timeout_s": 1, "deny_network": true, "deny_signals": true, "deny_read": ["/path/with/files"]}'
mas-ctl verify --plugin confined --kind execute_sandbox --only XS-10 --details   # the write confinement alone
```

Two projects are close in purpose, and neither is used here. agntcy/shadi, with its `shadictl` tool, is a possible
stronger backend, hardening the host that runs a skill. OpenEnv describes environments with `reset`, `step` and `state`,
which is nearer to what MAS Lab calls a scenario than to this sandbox.

## How each lever is checked

A lever that is a plugin has a contract in the testkit, with a deliberately broken plugin per invariant. A lever that is
kernel configuration has a conformance test that replaces its enforcement with one that does not enforce, and must see
it fail. `mas-ctl verify --plugin NAME` runs every contract a plugin implements; `--kind` and `--only` narrow it
([Verify a spec](verify.md)).

| Lever | Check | Mutant that must fail |
| --- | --- | --- |
| policy file formats (kind `sandbox_policy`) | SB-01 to SB-08: a good file is read, reading leaves nothing behind, what the sandbox cannot enforce is reported, a missing or malformed file is refused | `testkit/tests/test_sandbox_policy_kit_catches.py`: one broken format per invariant |
| `confined` sandbox (kind `execute_sandbox`) | XS-01 to XS-14: result and exception through the child, host directory and environment back, own place, write confinement, network, signals, limits, reads | `testkit/tests/test_execute_sandbox_kit_catches.py`: one broken sandbox per invariant, with the out-of-process ones for XS-01, XS-02, XS-08 |
| `budget` tokens, cost, session time | GV-19, GV-20 and the call ceilings GV-10 to GV-12 of the governance kit | `testkit/tests/test_governance_limits_kit_catches.py`, and the registered plugin with its enforcement removed |
| `resource_limit` memory and CPU | GV-19, GV-20 | the same, with `refusal` removed |
| Tool `timeout_seconds`, `engine.timeout` | KL-01 to KL-03 on the kernel (`mas.testkit.contracts.kernel_limits`) | `testkit/tests/test_kernel_limits_kit_catches.py`: timeout removed, `engine.timeout` ignored, the larger bound applied, a default timeout |
| `traces.max_bytes` | KL-04, KL-05 | cap ignored, no marker, records written after the cap, cap ignored when compressed, a default cap |
| `sys_stats` record | KL-06 | an empty record, a record where the system gives no numbers |

What is not checked: that a limit is *set* in your spec (that is what `--flavour prod-hardened` and your overlay write into the spec), the
`budget` plugin in `on_exceeded: respond` mode (the engine answers there, not the plugin), and any Linux behaviour of the
`confined` sandbox beyond its refusal to exist without a backend.

