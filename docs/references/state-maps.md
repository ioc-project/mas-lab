<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# State maps

A session keeps named maps in one registry (see [Snapshots vs checkpoints](snapshots.md)). Each map has one
writer, its owner. Any plugin may read a map through `config.state.view(name)`, which is read-only all the way
down. A plugin card says which maps its plugin owns and which it reads, so a missing dependency is a load error
and not a `KeyError` in the middle of a run.

## Declaring maps on a plugin card

A library row (`library.yaml`) names a map as the path `.state.<map>` under `effects`, the same vocabulary as
every other [live change](live-changes.md):

```yaml
- type: governance
  name: budget
  class: BudgetPlugin
  effects:
    reads: [.state.accounting, .state.usage]
```

| Key | Meaning |
|---|---|
| `writes` | Maps the plugin owns and publishes. A plugin map is declared as `<agent id>/<plugin id>`; the card lists the plugin's own name for it. |
| `reads` | Maps the plugin reads. Kernel maps are always available; any other map needs its publisher enabled. |

A path outside `.state` is a different effect and is checked the same way (see live changes). A card without
`effects` declares no map; its impact is not verified.

### What is checked

| Case | Where | Result |
|---|---|---|
| A card publishes a kernel map | agent load, `mas-ctl validate`, Control load | error: only the kernel writes it |
| Two enabled plugins publish the same map | agent load, `mas-ctl validate`, Control load | error naming both |
| A plugin reads a map no enabled plugin publishes | agent load | error naming the plugin to enable (every installed plugin whose card publishes the map) |
| The same, in one Control file | `mas-ctl validate` | warning: another Control of the same agent may publish it |

"Enabled" is the agent's plugin set: the union of the Controls that match it, in `governance` and
`observability`. The error is the dependency check; it does not enable anything. Auto-enabling the plugin it
names is not built.

## Kernel maps

Four maps belong to the kernel. A plugin reads them and never publishes them.

| Map | Holds | Written by |
|---|---|---|
| `accounting` | Admitted call counts and provider tokens per agent, and the call ids already counted | the kernel and the live LLM engine |
| `usage` | Per agent: `llm_calls`, `tool_calls`, `input_tokens`, `output_tokens` | nobody: rebuilt from `accounting` on every read |
| `roster` | Per agent id: `role` (the workflow node's `role`, or empty) and `model` | the session, once, when it has built its agents |
| `permits` | One-shot identity-tool permits; process-local, never checkpointed | the identity guard |

A call or token is counted once, in `accounting`. `usage` has no counter of its own, so the two cannot disagree,
and a plugin that wants to count calls reads `usage` instead of keeping a count. `usage` and `roster` appear in
a checkpoint; a restore of `usage` is overwritten by what `accounting` gives back.

```python
row = config.state.view("usage").agents.get(config.agent_id)
used = row.llm_calls if row else 0
others = {a: r.model for a, r in config.state.view("roster").agents.items()}
```

An agent's registry holds its own counts, so `usage` has one row there; `roster` holds the whole session.
