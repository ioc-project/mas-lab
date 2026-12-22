<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# `mas-ctl compile`

`mas-ctl compile` shows you what a run will really use. You write a short manifest. At run time MAS Lab adds the
default values, applies your overlays and works out the links between agents. `compile` does the same steps and
prints the result, so you can read it, check it, or save it. It changes nothing on disk unless you pass `-O`.

Part of [References → CLI](../references/index.md#cli). Topic index: [command line](index.md).

Three words, in plain terms:

- A **manifest** is a YAML file that describes an agent or a MAS (a team of agents).
- An **overlay** is a small YAML file that changes a manifest without editing it. See the [overlay manifest](../manifests/overlay.md).
- A **Control** is a YAML file that adds rules to an agent, such as limits or governance. See the [glossary](../glossary.md).

## Example 1: one agent

You write 8 lines. This is `docs/tutorials/01-building-an-agent/agent.yaml`:

```yaml
apiVersion: mas/v1
kind: Agent
metadata:
  name: qa-agent
spec:
  models:
    - model: gpt-4o
  description: Answer general knowledge questions.
  context:
    intent: "Answer general knowledge questions."
    role: |
      Answer questions clearly and concisely.
```

Print what a run will use:

```bash
mas-ctl compile agent.yaml
```

```yaml
apiVersion: mas/v1
kind: Agent
metadata:
  name: qa-agent
spec:
  models:
  - model: gpt-4o
    context_window: 128000      # added: the model's window
    temperature: 0.7            # added: sent on every call
    on_truncation: warn         # added: what to do when a prompt is too long
  description: Answer general knowledge questions.
  context: ...                  # as you wrote it
  design_pattern:               # added: you did not choose one, so the default (react)
    type: react@v1
    params: {max_cot_pass: 1, parallel: true}
  context_manager: ...          # added: summarise old turns, keep the last 10
  assembler: ...                # added: the default prompt assembler
  communication:                # added: the agent receives work when it is delegated to
    receive_api: {type: on-delegation, params: {when_busy: queue}}
```

Every line marked "added" is a value you did not write. Nothing is hidden: a limit that is not set (a step cap, a
timeout) does not appear, so its absence means "no limit".

Now stack an overlay on top. `-o` can be repeated, and a later overlay wins:

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml -o overlays/memory.yaml
```

The output is the same agent with the overlays' tools and memory merged in. Save it with `-O`:

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml -O compiled-agent.yaml
```

## Example 2: a MAS

A MAS manifest lists the agents and who delegates to whom (`workflow`). From the trip-planner of
[tutorial 2](../tutorials/02-creating-a-mas/README.md), `mas.yaml` says:

```yaml
spec:
  agency:
    agents:
      - {id: moderator, ref: agents/moderator/agent.yaml}
      - {id: schedule_agent, ref: agents/schedule-agent/agent.yaml}
      # ... two more
  workflow:
    entry: moderator
    nodes:
      - {id: moderator, delegates_to: [schedule_agent, itinerary_agent, concierge_agent]}
```

The overlay `overlays/linear.yaml` changes the moderator's design pattern to `deterministic_linear`. Compile with the
overlay and put everything in one file:

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml --layout bundle -O team.yaml
```

In `team.yaml` every agent is written out in full, so you can read the team in one place. For the moderator you
will find:

```yaml
- kind: Agent
  metadata: {name: moderator}
  spec:
    design_pattern:
      type: deterministic_linear      # from the overlay
    communication:
      peers:                          # worked out from the workflow
        - id: schedule_agent
        - id: itinerary_agent
        - id: concierge_agent
```

Two things happened that you did not write: the overlay changed the pattern, and the `workflow` was turned into the
list of peers each agent can talk to. Each agent also got the defaults of Example 1.

To get one file per agent instead (easier to edit and diff), write to a folder:

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml -O ./compiled/
```

The folder holds `mas.yaml` and an `agents/` directory. Relative paths inside are rewritten so
`mas-ctl validate ./compiled/mas.yaml` works from where the files are.

## What a MAS gives each agent

A compiled agent is complete: it shows everything the run gives it, including what comes from the MAS. Nothing is
added at run time that you cannot read in the file, apart from the values listed under "Run-time settings" below.

| Comes from the MAS | Where it shows in the agent |
| --- | --- |
| Who the agent may delegate to (`workflow`) | `spec.communication.peers` |
| The MAS's model, when the agent names none | `spec.models[0].model` |
| Overlay patches for this agent (`agents:` in an overlay) | the field they change |

```yaml
# agent moderator, after `mas-ctl compile mas.yaml`
spec:
  models:
    - {id: main, model: gpt-4o-mini}   # the agent named none: taken from the MAS
  communication:
    peers: [{id: schedule_agent}, {id: itinerary_agent}]   # from the MAS workflow
```

Run-time settings that no file holds: `--model` on the command line, the experiment's model, the infra's
`models.defaults.llm`, and context windows the run resolves after the infra's model mappings. A model row that
names a model gets `context_window` and `on_truncation` from the model catalog when you compile; a run resolves the
same values from the same catalog.

## Questions compile answers

| You want to know | Command |
| --- | --- |
| What will this agent really run with? | `mas-ctl compile agent.yaml` |
| What did my overlay change? | `mas-ctl compile agent.yaml -o overlays/x.yaml --no-defaults` (shows only what you and the overlays wrote) |
| Who can each agent talk to in my MAS? | `mas-ctl compile mas.yaml` and read `communication.peers` |
| Is this limit really set? | Compile and look for it. A limit that is not set is not printed. |
| Which setting comes from a Control or the infra, not the agent? | The comment header of the output lists them, see [Which spec owns which setting](#which-spec-owns-which-setting) |
| Which Flavour or placement will a run use? | `mas-ctl compose` (not `compile`) |

## What "resolved" means

"Resolved" is the Agent or MAS as it is in memory just before a run starts: your manifest, plus your overlays, plus
the filled defaults. `compile` applies an overlay whose `target.kind` is `Agent` to each agent file of a MAS.

`compose` and `run-mas` work a little differently. They merge MAS overlays onto the MAS document and agent overlays
onto the agent file when it loads, and keep each agent as `{id, ref}`. Use `compile` to read or save YAML. Use
`compose` to see how the run is bound to infrastructure and where agents are placed.

## Other manifest kinds

`compile` also accepts any document with a registered schema: infrastructure leaves (`InfraMiddleware`, `LLMProxy`, `ToolServerRegistry`, `Application`, `RuntimeEngine`), tools, libraries, datasets, deployments, experiments, and pipelines. The override prefix is that file's kind (`agent:`, `infra:`, `flavour:`, `library:`, `config:`, …). For documents without a declared kind, select the schema with `--kind` (for example `config`).

```bash
mas-ctl compile infra/llm-cache.yaml \
  --override 'infra:spec.params.allow_write=true' \
  --override 'infra:spec.params.raise_on_miss=false'
mas-ctl compile config.yaml --kind config \
  --override 'config:defaults.model="my-model"'
```

The result is a single document, printed or written with `-O`. The original file is unchanged. Non-Agent/MAS documents receive no runtime defaults or reference expansion. File overlays on those targets are rejected; use ordered `--override` assignments. Omitted fields the schema documents may be created. Values and the result are checked against the selected schema. `$op` is only available for existing supported spec overlay targets.

## Task guide

### Print the resolved Agent

```bash
mas-ctl compile docs/tutorials/01-building-an-agent/agent.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/tools.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/skills.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/memory.yaml
```

Repeat `-o` to stack overlays. Later overlays win.

### Save one agent to a file

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml -O compiled-agent.yaml
```

### Save a MAS as a folder

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml -O ./compiled/
```

The folder holds `mas.yaml` and an `agents/` directory with rewritten refs.

### Save a MAS as one file

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml --layout bundle -O team.yaml
```

Agents are inlined under `spec.agency.agents`.

### Patch one field without an overlay file

```bash
mas-ctl compile agent.yaml --override '.agent.spec.context.role="reviewer"'
```

Use `.agent` for a standalone Agent. Use `.mas` for a MAS, and `.mas.agent[id]` for one nested agent. See [Agents in a MAS](overrides.md#agents-in-a-mas).

### Cap tokens on every model entry

```bash
mas-ctl compile agent.yaml --override '.agent.spec.models[*].max_tokens=4096'
```

### See only the overlay merge

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml --no-defaults
```

The output holds what the author and the overlays wrote and nothing else: no filled defaults, and for a MAS no `communication.peers`, `agency` or tool names derived from the workflow. Explicit values are never overwritten, with or without defaults.

## Output layouts

`--output` / `-O` is a folder for a MAS tree. It is a file for a single agent and for `--layout bundle`. Omit it to print a bundle document on stdout.

| Layout | Agent | MAS | Use it to |
| --- | --- | --- | --- |
| `auto` (default) | File or stdout | A directory gives a tree. A `.yaml` path gives a bundle. | Cover the usual cases. |
| `tree` | `agent.yaml` in a folder | `mas.yaml` plus the original `agents/…` paths | Diff, re-validate, or re-run with the same file layout. |
| `bundle` | One Agent YAML | One MAS YAML with inlined Agent documents | Snapshot or review what the runtime saw. |

A bundle is valid input. `agency.agents` accepts either `{id, ref}` or a full `kind: Agent` document. A folder is better for editing. It also suits `mas-ctl validate` and `run-mas`, which expect separate agent files.

Relative file refs (`./…`, `../…` in `ref` and `module_path`) are rewritten to reach the same file from where the output is written: from the folder of each agent file in a tree, from the output file in a bundle or for one agent, from the current folder on stdout. A written tree or bundle therefore passes `mas-ctl validate` from where it is. Library scheme refs such as `samples:tools/…` and absolute paths stay as they are.

A tool ref an overlay adds is read from the overlay's folder (then the folders above it, as `mas-ctl validate` does), and the compiled agent holds the ref rewritten for the agent's folder. An overlay can sit at any depth.

## Defaults that compile fills

Omitted plugin slots are filled from the same accessors the runtime uses (`defaults.yaml`).

The model is not baked in. When neither the agent nor its MAS names a model, it compiles to `any`. An agent that names none takes the MAS's model, and the compiled agent says so (see "What a MAS gives each agent"). At run time the model follows the [MAS model resolution](../manifests/mas.md#modelentry) chain (CLI, Agent, MAS, experiment, infra `models.defaults.llm`, workspace `config.yaml`). The package `defaults.yaml` model is not used.

- `spec.design_pattern`: package default `react`. The string `design_pattern: cot` equals `{type: cot}`. Compile fills `params.max_cot_pass: 1` and `parallel: true`. It omits `max_steps` unless the agent or an overlay sets it.
- `spec.models[0]`: the MAS's model when the agent names none, else `model: any`. At run time `--model`, the experiment, the infra and local `config.yaml` can still set it, in that order, for a row that says `any`. A row that names a model also gets `context_window`, `max_tokens`, `temperature` (`0.7` unless the catalog says otherwise) and `on_truncation`, and `model_data`: the prompt-cache facts of the model, the data version and the cache markers a run places (see [Model data](../manifests/llm-model-catalog.md#the-facts-a-run-decided-on)).
- A MAS gets no defaults of its own: its `spec.models` stays as written (omitted means `any`). Each agent gets the defaults above.
- A limit that is unset is omitted (`max_steps`, `max_spawns`, a timeout): nothing in a compiled file hides a limit. See [limits](../references/hardening.md#the-levers).
- `spec.context_manager`: `summarising`, `keep_turns` 10, `hysteresis_ratio` 0.1, `summarizer: llm`, safety margin 0.1, `compaction` (`in_turn: summarize`, `threshold_ratio: 0.8`, `keep_rounds: 2`, `on_provider_overflow: retry`).
- `spec.assembler`: package default `assembler`. Compile fills `emit_segments: true` and `always_reassemble: false`.

### Which spec owns which setting

An attribute lives in one spec. `compile` writes the ones that are fields of the Agent or MAS and reports the others in the header of the output, under the spec that owns them, with the value this agent resolves to (the owner's own setting if it has one, else the kernel default). A setting with no value, such as a limit left unset, is not listed.

| Setting | Owner spec | Where `compile` shows it |
| --- | --- | --- |
| `design_pattern` and its `params` (`max_cot_pass`, `parallel`, `max_steps` when set) | Agent `spec.design_pattern` | written in the agent |
| `models[]` (`context_window`, `max_tokens`, `temperature`, `on_truncation`) | Agent `spec.models` (a MAS may set the default row) | written in each row that names a model |
| `context_manager`, `assembler`, `communication.receive_api`, `system_plugins` | Agent | written in the agent |
| Next hops (`communication.peers`) | MAS `workflow`, copied to each agent | written in each agent; not with `--no-defaults` |
| `max_gov_retries`, `gov_policy_profile`, `gov_ingress_profile` | `Control` governance stanza (or the leftover `spec.governance`) | header, under "Control (or spec.governance)", per agent |
| `queue_depth`, `tool_worker`, `tool_concurrency`, `max_auto_steps` | `RuntimeEngine` infra (`spec.engine`) | header, under "RuntimeEngine infra (spec.engine)" |
| Retry layers, circuit breaker, call pipeline | infra `Stack` / pipeline | `mas-ctl infra show`; not part of an Agent or MAS file |
| `require_usage`, `bind`, Control attachments | Flavour | `mas-ctl compose` |

Example, a MAS where a Control sets `max_gov_retries: 5` for agent `b` only:

```bash
mas-ctl compile mas.yaml --control ctl.yaml@b
```

```text
# Run-time settings not written in this file (a), by the spec that owns them:
#   Control (or spec.governance): max_gov_retries=2, gov_policy_profile=BLOCK_DESTRUCTIVE, gov_ingress_profile=PERMISSIVE
#   RuntimeEngine infra (spec.engine): queue_depth=32, tool_worker=thread
# Run-time settings not written in this file (b), by the spec that owns them:
#   Control (or spec.governance): max_gov_retries=5, gov_policy_profile=BLOCK_DESTRUCTIVE, gov_ingress_profile=PERMISSIVE
#   RuntimeEngine infra (spec.engine): queue_depth=32, tool_worker=thread
```

The runtime resolves automatic context windows after infra model mappings. Compile does not freeze an unknown or remappable model to a generic window. Unknown models use the 128,000-token fallback and log a warning. See [Context Management](../references/context-management.md).

## Options

| Flag | Default | Description |
| --- | --- | --- |
| `-o` / `--overlay` | none | Overlay YAML. Repeatable. Later wins. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file (repeatable). Observability and governance stay on the Control; compile does not copy them onto the agent. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour whose `spec.control` attaches Controls the way `chat` does. Compile does not copy those lists onto the agent. |
| `--override PATH=VALUE` | none | Schema-backed session-tree override. Repeatable. Applies after overlays. |
| `--kind SCHEMA` | none | Registered schema for a document without a declared kind. |
| `-O` / `--output` | stdout | Directory or YAML file to write. |
| `--layout auto\|tree\|bundle` | `auto` | Output shape. See the layout table. |
| `--no-defaults` | off | Write only what the author and the overlays set. It also drops the wiring a run derives from the MAS: next hops (`communication.peers`), `agency` and tool names. |
| `--no-validate` | off | Skip schema validation. |
| `--no-header` | off | Omit the generated-by comment. |
| `--out DIR` | `NAME.compiled` beside the policy | Same as `-O`. For a team policy, the folder the compiled files go to. |
| `--check` | off | Team policy only: write nothing, exit 1 when the files on disk are not what the policy gives (for CI). |

Flavour and infra file overlays are skipped when compiling Agent/MAS specs. You cannot apply a MAS overlay to an Agent manifest. Other kinds take `--override` with that kind as the prefix (or `--kind` when the file has no `kind:`).

For target names, patch schemas, selectors, wildcards, precedence, and compatibility rules, see the [override reference](overrides.md) and the [overlay manifest reference](../manifests/overlay.md).

## A team policy

A file with `schema: team-policy/v1` (who may delegate or send to whom, the budget slice of each delegation, ordered and approved steps) is compiled instead to the `machine/v1` tables, `carries:` and `communication.peers` of every agent: `mas-ctl compile team.policy.yaml --out DIR`, byte for byte the same each time; `--check` says whether `DIR` is up to date. Overlays, controls, flavours and the other manifest options do not apply to it. See [Team policy compilation](../references/policy-compile.md).

## See also

- [Tutorial 1](../tutorials/01-building-an-agent/README.md): overlay stack
- [Tutorial 2](../tutorials/02-creating-a-mas/README.md): MAS topology overlays
- [`mas-ctl compose`](mas-ctl.md#other-commands): effective bind and placement
- [summarization.md](../manifests/summarization.md): compiled `summary_threshold`, summarizer model, and `params.instructions`
- Example: [summarizer-override](https://github.com/ioc-project/mas-lab/tree/main/library-standard/examples/context/summarizer-override)
