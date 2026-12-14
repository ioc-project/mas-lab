<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Hardening: limits and guards are spec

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
| A transient or unavailable engine error is retried, a fatal one stops | `retry_on_error` in the same Control |

Change a value for one agent with `settings` on the Control row, or write your own Control file
([control.md](../manifests/control.md)).

## Limits an agent spec carries

Each of these is unset by default. Set it where it belongs: in the agent manifest, the infra manifest or the runtime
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
| Tool call | `timeout_seconds` on a tool; `timeout` on an MCP tool server | no limit of its own |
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
