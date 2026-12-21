<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# MAS manifest (`kind: MAS`)

**Package:** `runtime/` · **Schema:** `mas.schema.yaml` · **apiVersion:** `mas/v1`

A **MAS** (multi-agent system) manifest (`mas.yaml`) declares a team of **agents** and the **workflow** between them: who delegates to whom. Delegation means one agent hands a task to another through a tool call.
Write one when two or more agents cooperate, or when an **experiment** needs a named application to run.
An experiment points at a MAS. Its **scenarios** apply **overlays** (YAML patches) to change the topology (the team shape) or governance.

Minimal working MAS:

```yaml
apiVersion: mas/v1
kind: MAS
metadata:
  name: trip-planner
spec:
  agency:
    agents:
      - id: broker
        ref: ./agents/broker.yaml
      - id: flights
        ref: ./agents/flights.yaml
  workflow:
    entry: broker
    nodes:
      - id: broker
        delegates_to: [flights]
      - id: flights
```

Terms: [glossary.md](../glossary.md). Hub: [README.md](README.md).

## Contents

- [Top-level fields](#top-level-fields), [`metadata` fields](#metadata-fields), [`spec` fields](#spec-fields)
- [Sub-schemas](#sub-schemas): `intent`, ModelEntry, Agency, AgentEntry, Workflow, WorkflowNode, Topology, Transport, Framework, MemoryStores, Telemetry
- [Topology, workflow, and routing](#topology-workflow-and-routing), [Concurrency model](#concurrency-model)
- [Standalone workflow manifest](#standalone-workflow-manifest-kind-workflow)
- [Schema source](#schema-source)

---

## Top-level fields

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `apiVersion` | `string` | yes | Must be `mas/v1`. |
| `kind` | `string` | yes | Must be `MAS`. |
| `metadata` | object | yes | Identity and defaults. See [`metadata` fields](#metadata-fields). |
| `spec` | object | yes | Runtime behaviour. See [`spec` fields](#spec-fields). |
| `intent` | object | no | What this system knows and can do. See [`intent`](#intent). Use this top-level form in a base manifest. Overlays patch it through `spec.intent`. |

Extension properties (`x-*`) are allowed at the top level. The runtime ignores them.

---

## `metadata` fields

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `name` | `string` | **yes** | — | Unique MAS identifier. Used in run output paths and agent URNs. |
| `version` | `string` | no | `"0.1.0"` | Semver string (`major.minor.patch`). |
| `description` | `string` | no | `""` | Human-readable description. |
| `tags` | `string[]` | no | `[]` | Free-form tags for filtering and grouping. |
| `default_flavour` | `string` | no | `"local"` | Name of the flavour to use when none is specified on the CLI. |

Extension properties (`x-*`) are allowed and ignored by the runtime.

---

## `spec` fields

No fields are required; an empty `spec: {}` is valid.

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `models` | `ModelEntry[]` | `[]` | Default model slots inherited by agents; `model: any` resolves through experiment, infra, and workspace defaults. See [`ModelEntry`](#modelentry). |
| `agency` | object | — | Participants and delegation targets. See [`Agency`](#agency). |
| `agents` | array | `[]` | Short-form agent references or inline Agent definitions. Same effect as `agency.agents` on a base manifest. In a MAS overlay, `spec.patch.agents` accepts per-agent patches or `$op` collection operations. |
| `workflow` | object | — | Entry point and delegation graph. See [`Workflow`](#workflow). |
| `topology` | object | — | Who may reach whom, as a named shape. See [`Topology`](#topology). |
| `send_api` | array | — | What the model gets of `send`: rows `{type, agents, ...params}`. See [Send API](#send-api). |
| `receive_api` | array | — | What happens to a message that arrives, per agent: rows `{type, agents, params}`; the first row naming an agent is used, the agent's own `communication.receive_api` wins. See [Send API](#send-api). |
| `transport` | object | — | Communication protocol config (not read at run time in this release). See [`Transport`](#transport). |
| `framework` | object | — | Framework surface adapter. See [`Framework`](#framework). |
| `tools_ref` | `string` \| null | `null` | MAS-level logical tool-set name (lowercase id, no paths or extensions) for an infra `ToolRegistry`. Validated only; this release does not load tools from it. Declare tools on each agent's `spec.tools`. |
| `memory_stores` | object | — | Named memory store artifact paths. The lab validator checks the files exist. Not read at run time. See [`MemoryStores`](#memorystores). |
| `telemetry` | object | — | Telemetry output config. `mas-ctl run-mas` does not read it. See [`Telemetry`](#telemetry). |
| `params` | `object` | `{}` | Free-form string key/value params for lab and benchmark tooling. The runtime kernel does not consume them. |
| `capabilities` | `object` | `{}` | Free-form capability declarations that manifest loading reads. The runtime kernel does not consume them. |
| `intent` | object | `{}` | Overlay-patchable intent block. In a base manifest, use the top-level `intent` field instead. |
| `middleware` | — | `null` | Reserved. |

#### Not used yet

- `transport`: `mas-ctl run-mas` does not read it.
- `tools_ref`: the schema validates it, and this release loads no tools from it.
- `memory_stores`: the lab validator checks the paths. The runtime does not load them.
- `telemetry`: `mas-ctl run-mas` does not read it.

At run time, the Flavour selects agent-to-agent transport: its `spec.bind.agent_comm` names the infra rows calls ride ([flavour.md](flavour.md#bind)). With no chain, calls use the library default `agent_comm` plugin (`local`, in-process). `spec.transport` does not select it, and the MAS has no `agent_comm` field.

---

## Sub-schemas

### `intent`

_Used by:_ top-level `intent` (and `spec.intent` for overlays)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `summary` | `string` | `""` | Short description of what this system knows and can do. Used in emulation and agent cards. |

**Example:**

```yaml
intent:
  summary: "Books travel: flights, hotels, and itineraries."
```

---

### ModelEntry

_Used by:_ `spec.models[]`

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `model` | `string` | **yes** | — | LiteLLM model id or `any` to inherit the resolved model slot. |
| `id` | `string` | no | `main` | Model slot identifier. |
| `temperature` | `number` | no | — | Sampling temperature, from `0` to `2`. |
| `max_tokens` | `integer` | no | — | Completion token limit; must be at least `1`. |
| `max_completion_tokens` | `integer` | no | — | Explicit answer + reasoning cap; wins over `max_tokens`. |
| `on_truncation` | string or object | no | — | Action on `finish_reason: length`; see [agent.md — Output-token limits](agent.md#output-token-limits). |
| `context_window` | `integer` | no | — | Model context-window size; must be at least `1`. |

The MAS row is a subset of the Agent [`ModelEntry`](agent.md#modelentry). Other sampling and reasoning fields belong on agent rows.

Model resolution runs in this order:

1. An agent that omits `spec.models`, or sets `model: any`, inherits the MAS primary entry (`id: main`).
2. A MAS `model: any` falls back to the experiment's `models.main` or `model`.
3. Then infra `models.defaults.llm`, then `models.mappings.default`.
4. Then workspace `config.yaml` `defaults.model`. The package `defaults.yaml` model is not used.

---

### Agency

_Used by:_ `spec.agency`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `agents` | `AgentEntry[]` | `[]` | Ordered list of agent participants. See [`AgentEntry`](#agententry). |
| `discover_peers` | `boolean` | `false` | Ask the peer links of the infra Application rows which agents they serve, once at startup, and add a route for each answer below the explicit ones. A link without `alist_agents()` adds none; a failed scan is logged and the manifest's routes stand. |

---

### AgentEntry

`spec.agency.agents[]` and the short-form `spec.agents[]` have different reference requirements.

#### Agency entry (`spec.agency.agents[]`)

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | `string` | **yes** | Logical agent id used by workflow nodes and delegation targets. |
| `ref` | `string` | one of `ref`, `endpoint` or an inline Agent | Path to an Agent manifest relative to the MAS manifest: we host the logic. |
| `endpoint` | `string` | one of `ref`, `endpoint` or an inline Agent | Name of an infra `Application` row: someone else hosts the member, and the row says how to call it. |
| `count` | `integer` | no | Number of agents this entry stands for, 1 or more. Omit for one agent. See [Groups of agents with `count`](#groups-of-agents-with-count). |

A list holds **members**, named participants that can be called at an address. An entry is exactly one of three things:

| The entry | Who hosts the member | Run by |
|-----------|----------------------|--------|
| `ref` | we host the logic: an Agent spec | MAS Lab, natively |
| `endpoint` | someone else hosts it, at the infra Application row named | the agent already running there, called as it is. With `bind.agents.<id>.harness` in the Flavour, MAS Lab serves a front in front of it. See [Harness](../references/harness.md) |
| an inline Agent | we host the logic, written in the MAS | MAS Lab, natively |

An entry with none of the three is a schema error. An `endpoint` that names no Application row is refused by `mas-ctl validate` and `mas-ctl compile`; `compile` prints one `member` line per entry. A row with the same name as the member is not used unless `endpoint:` names it.

#### Short-form entry (`spec.agents[]`)

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `ref` | `string` | **yes** | Path to an Agent manifest. |
| `id` | `string` | no | Logical agent id; derived from the referenced manifest when omitted. |

#### Form B — inline agent definition

Either list also accepts a full embedded `kind: Agent` manifest, with the same fields as a standalone `agent.yaml`. `kind`, `metadata`, and `spec` are required. `apiVersion` is optional. The row id is `metadata.name`.

**Example:**

```yaml
agency:
  agents:
    - id: broker
      ref: ./agents/broker.yaml       # Form A
    - kind: Agent                      # Form B — inline
      metadata:
        name: summariser
      spec:
        description: "Summarises findings."
```

---

### Groups of agents with `count`

An agency entry can set `count: n`. The entry creates a group named after its `id` and mas-ctl expands it into `n` agents, `<id>-1` to `<id>-n`. The group is implicit: nothing is written for it in the spec. Use this for a scaling study that varies the number of agents with one number.

```yaml
spec:
  agency:
    agents:
      - id: moderator
        ref: ./agents/moderator.yaml
      - id: worker
        ref: ./agents/worker.yaml
        count: 4          # worker-1 .. worker-4
  workflow:
    entry: moderator
    nodes:
      - id: moderator
        delegates_to: [worker]   # a group id expands to all its members
```

The rules:

- `count` is an integer of at least 1. The ids are `<id>-1` to `<id>-<n>`. The suffix is always added. `count: 1` gives `worker-1`.
- `member_name` renames the copies: `member_name: "leaf-{id}"` gives `leaf-1`, `leaf-2`; `{id}` is the index from 1 (`{id:02d}` pads it) and `{group}` is the entry `id`. It must use `{id}` and give distinct ids. mas-ctl removes it from the copies.
- Expansion marks each copy row of a `ref` entry with `group: <id>`; mas-ctl writes it, do not author it. A marked copy is named after its id on load; members of an explicit group keep their own names.
- Every copy uses the same `ref`, or the same inline definition. Compose, `run-mas`, and overlay `$all` identify an inline copy by `metadata.name`.
- A group id in `delegates_to` expands to all its copies. A workflow node whose **id** is the group becomes one node per copy, with the same settings. A copy node that collides with a node you wrote (`worker-1`) is an error.
- `workflow.entry`, `spec.entry_agent`, and a node's `agent` field name one agent. A group is allowed there only when `count` is 1 (rewritten to `<id>-1`). More than one copy is an error.
- Overlay targets that name the group apply to every copy. Overlay patches use the group id; they do not target compiled copy ids such as `worker-1`. If a patch for a copy id reaches expansion, the copy's own patch wins over the group's, in any order.
- Control `agents:` and Flavour `bind.agents.<id>` that name the group apply to every copy. A copy-specific key wins over the group key.

#### Explicit groups

`count` makes an implicit group of copies. To group agents that differ, name the group and its members in `spec.agency.groups`:

```yaml
spec:
  agency:
    agents:
      - {id: critic, ref: ./agents/critic.yaml}
      - {id: verifier, ref: ./agents/verifier.yaml}
      - {id: worker, ref: ./agents/worker.yaml, count: 4}
    groups:
      reviewers: [critic, verifier]
      everyone: [critic, worker]      # a count group stands for its copies
```

A member is an agency agent or a count group. Groups do not nest, a group id may not be an agent id or a count group id, and an unknown member is an error. Overlay `$op.remove` takes a group id (it removes the members and the group) or a member (it leaves its groups; an emptied group goes). A member can be in several groups. Patches and Control entries that reach a member through two groups are applied in key order, and a Flavour `bind.agents` that sets one member differently through two groups is an error; name the agent to decide. A group is used like a count group: in `delegates_to`, workflow nodes, overlay patches, Control `agents:` and Flavour `bind.agents`. The expanded manifest lists every group, count groups included, under `spec.agency.groups`.
- Each copy's Agent manifest is named after its id (`metadata.name: worker-2`).
- A generated id that equals another agent's id is an error. For example, `worker-2` written by hand next to `worker` with `count: 3`.
- `count` needs a `ref` or an inline definition. A member with `endpoint` cannot have a count.
- `count` is not valid on the short-form `spec.agents`.
- An inline Agent entry is named by `metadata.name`; any other entry by `id`, then `name`. The copies of an inline entry are named `<name>-<index>`.

An overlay can set the count. Expansion runs after the overlays are applied:

```yaml
target:
  kind: MAS
patch:
  agents:
    $op:
      replace:
        - id: worker
          ref: ./agents/worker.yaml
          count: 6
```

A count-only overlay sets `count` by agency id and leaves the other entries alone. Use it for a sweep:

```yaml
target:
  kind: MAS
patch:
  agents:
    $op:
      count: {worker: 2}
```

Each id must match an entry in `spec.agency.agents`, or the overlay fails. The value follows the same rule as `count`: an integer of at least 1. The op runs before expansion, so it needs the authored manifest, not an expanded one (`worker-1`, `worker-2`).

Adding `count` to an entry that had none changes its id. `worker` becomes `worker-1` and `worker-2`. Declare `count` in the base manifest for a sweep, so the ids stay the same across the variants.

Not provided:

- Text templating in prompts. There is no `{index}` substitution. A copy differs from its group only by its id.
- Overlay patches for one copy by index. Every copy of a group gets the same overlay patch. Control selectors and Flavour `bind.agents` may still name one copy.

### Adding or removing MAS agents with overlays

In an overlay that targets a MAS, `spec.patch.agents.$op` edits `spec.agency.agents`:

```yaml
target:
  kind: MAS
patch:
  agents:
    $op:
      remove: [schedule_agent]
      add:
        - id: generalist
          ref: ./agents/generalist.yaml
```

`add` and `replace` entries require both `id` and `ref`. `remove` takes agent ids. `clear: true` empties the participant list. `count` maps agency ids to counts (see [Groups of agents with `count`](#groups-of-agents-with-count)). These operations are valid only in an Overlay patch. `agents_add` and `agents_remove` are not schema fields.

---

### Workflow

_Used by:_ `spec.workflow`

Declares the entry point and the delegation graph. The embedded `MAS.spec.workflow` has `entry` and `nodes`. It has no `type` or `edges` field. `entry` is the agent that receives the user query. It does not change which leftover tools that agent offers. Each agent's leftover `delegate_to_<id>` tools come from its own `delegates_to` (deprecated, still implied). Set `behavior.delegation_style: none` on an agent to keep the topology and the send path without offering the model those tools. A linear, parallel, or single design pattern on an agent uses that agent's list as its next hop. An empty `delegates_to` means the model sees none of those tools. Hiding the tools is not a lock: a model call to a hidden `delegate_to_<id>` name for a declared peer still runs unless `gov_no_undeclared_tool` blocks it (it is in `with-hardened`).

| Field | Type | Description |
|-------|------|-------------|
| `entry` | `string` | ID of the entry agent, the first to receive the user request. |
| `nodes` | `WorkflowNode[]` | Agent nodes in the workflow graph. See [`WorkflowNode`](#workflownode). |

**Example:**

```yaml
workflow:
  entry: broker
  nodes:
    - id: broker
      delegates_to: [flights, hotels]
    - id: flights
    - id: hotels
```

---

### WorkflowNode

_Used by:_ `spec.workflow.nodes[]`

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `id` | `string` | **yes** | — | Node identifier. Must match an `agency.agents[].id`. |
| `delegates_to` | `string[]` | no | `[]` | IDs of leftover `delegate_to_<id>` tools offered to the model. A pattern that sends itself uses this list as the next hop. An empty list means none of those tools. Deprecated, still supported, no removal date. An empty list does not warn. |
| `peers` | `string[]` | no | `[]` | IDs of agents this node can reach without delegating to them: the agent declares them as peers (send path and governance keep them) and the model is offered no `delegate_to_<id>` tool. `spec.topology` writes it; you may write it too. A name also in `delegates_to` is a delegation. |
| `role` | `string` | no | — | Role label, informational. |
| `agent` | `string` | no | — | Agent id override, for when the node id differs from the agent id. |
| `dispatch` | `string` | no | — | Deprecated, still accepted, ignored. Validation warns once and lists the nodes that set it. A node does not fan out to its peers; the model chooses parallel tool calls. |
| `config` | `object` | no | `{}` | Plugin-specific parameters. Keys depend on the pattern. |
| `description` | `string` | no | `""` | Node description, informational. |

`mas-ctl validate`, `compose`, and `run-mas` print one warning per compose when any node has a non-empty list. A second compose prints it again. `--no-validate` is silent. Overlay patches that set a non-empty list warn too.

---

### Topology

_Used by:_ `spec.topology`

A shape instead of a list of links. `kind` names an installed `topology` plugin and `params` configures it. mas-ctl loads the plugin and writes what it returns where the rest of the system already reads it: each agent's reachable peers (`workflow.nodes[].peers`), the groups the shape publishes (`spec.agency.groups`) and the entry agent (`workflow.entry`, only when none is named). A topology never creates or renames agents: the agents are `spec.agency.agents`, so a topology and a roster can be changed independently (an overlay swaps one without the other). The shape runs over the agents `members` names, by agent or group name (a group stands for its members, in the order it lists them); with no `members` it runs over the whole agency in roster order, after `count` groups are expanded.

A topology says who can reach whom and in which direction. It never says who owns a task, who decides or when to stop.

### Send API

`spec.send_api` lists the send APIs the agents get (what the model sees of `send`: tools `delegate_to_<id>`, `send`, `send_to_<id>`, `list_addresses`; see [Send API](agent.md#send-api)). A row is `{type, agents, ...params}`: `agents` (names or `*` patterns, default every agent) says who gets it, the other keys are the plugin's parameters (`to`, `intents`, `name`, `roster`). mas-ctl writes the result into each agent's `communication.send_api`. An agent's own list replaces the rows that apply to it; `"$add"` in its list keeps them, at that position. With no row, a MAS with `topology` gives `send` (plus `delegate_to` to agents with `delegates_to` links) and one without keeps `delegate_to`.

An agent has one receive API, so `spec.receive_api` rows are not merged: an agent's own `communication.receive_api` wins, else the first row whose `agents` names it (`receive_api: [{type: inbox, agents: [guest*]}]`). An overlay agent patch may set `communication.send_api` and `communication.receive_api` on one agent.

```yaml
spec:
  topology: {kind: star, params: {hub: editor}}
  send_api:
    - {type: send, agents: [editor], intents: [task, publish]}
    - {type: roster, agents: [editor]}
```

```yaml
spec:
  agency:
    agents:
      - {id: boss, ref: boss.yaml}
      - {id: worker, ref: worker.yaml, count: 4}
  topology:
    kind: star
    params: {hub: boss, members: [boss, worker]}   # boss reaches worker-1 .. worker-n; boss is the entry; groups: hub, leaves
```

Change `count` and the same topology covers any size. Name agents and groups, not positions: `hub` is an agent or a one-member group, `order` and `members` take agent or group names, and each end of a `custom` pair may be a group (`[boss, worker]` links `boss` to every worker; a pair inside one group links every two members). An unknown name is an error. To rename generated agents, set `member_name` on the `count` entry (see [Groups of agents with `count`](#groups-of-agents-with-count)).

| `kind` | Channels | `params` | Groups it publishes | Entry |
| --- | --- | --- | --- | --- |
| `full_mesh` | every pair of agents, both ways | `group` (a name: publish every agent under it, so one send reaches all the others; default none) | that group, when named | none |
| `star` | the hub reaches each other agent | `hub` (default: first agent), `directed` (default `true`; `false` lets leaves answer) | `hub`, `leaves` | the hub |
| `ring` | each agent to its two neighbours, the last joined to the first | `directed` (default `false`; `true` makes a one-way loop: each agent reaches only the next) | none | the first |
| `pipeline` | a path, each agent hands over to the next | `order` (default: roster order), `directed` (default `true`) | `first`, `last` | the first |
| `custom` | the pairs you list | `links` (`[from, to]` pairs), `directed` (default `false`) | none | none |

A shape with no parameter is one line: `topology: ring`.

Rules:

- An unknown `params` key, a `directed` that is not `true` or `false`, a parameter that does not fit the roster (a `hub` that is not an agent), an empty roster and an unknown `kind` are errors that `mas-ctl validate` reports.
- The groups a shape publishes (`hub`, `leaves`, `first`, `last`, and `all` for a `full_mesh` with `group: all`) are names for selecting agents, nothing more: not a shared channel and not a conversation. In a `star`, `leaves` names the leaf agents, and the leaves cannot reach each other. A published group cannot share an id with an agent or differ from a group of the same name in `spec.agency.groups`. Use them wherever a selector takes a group id, such as a Control or Flavour `agents:`.
- An overlay that sets `topology` replaces it whole, so a sweep over shapes is one overlay value per shape. An overlay that sets `send_api` merges its rows into the MAS's: a row replaces the one with the same `name`, else the same `type`, and any other is appended.
- Expanding twice gives the same result.
- Write a new shape by subclassing `mas.library.standard.lib.topology.Topology` (set `kind` and `allowed`, return the channels from `channels`; `groups` and `entry` are optional) and registering it under type `topology` in a `library.yaml`.

**Reach is kept in three places.** `spec.workflow.nodes[].delegates_to` lists the agents a node delegates to: the model is offered a `delegate_to_<id>` tool for each, and a design pattern's next hop is one of them. `spec.workflow.nodes[].peers` lists agents a node can reach without delegating to them; a topology writes it, and you may too. mas-ctl compiles both into the agent's own `spec.communication.peers`: a `delegates_to` name becomes `{id}`, a `peers`-only name becomes `{id, delegate: false}`, and an agent run alone may declare `communication.peers` itself. A `delegate: false` peer can be sent to (the send path and governance keep it) but is never offered as a tool and never a pattern's next hop. So `topology: star` alone lets the hub reach every leaf; adding `delegates_to: [worker-1]` on the hub makes it delegate to that one.

---

### Turn end

_Used by:_ `spec.turn_end` of an agent

A turn ends when the agent hands its token on. It does so itself with one termination: a `reply`, the answer of a
delegation (back to its caller), or a `send` with the end flag (`end: true`, offered to an agent with a `turn_end`;
with send `mode: pass` every send has it). A send with the flag that cannot be addressed is refused and sends nothing. A second termination in one turn is refused, and so is any send after the first. A send without the flag only
informs.

`turn_end` is a plugin slot, like `receive_api`: `{type, params}` or a name, `default` when `type` is left out. For
a turn that finished with no termination, the inbox asks the plugin `end(ctx)` for the call to make, once: a tool of
the agent's send APIs and its arguments, or nothing. The built-in `default` plugin returns the call written in its
params: `end` for a regular end and `error` for an error, each `{call, with}`; with no `error`, the failure is raised. The inbox makes that call through the send tool, the way the model's own call goes (the same address checks, ids
and one-termination rule), but the model is not offered it. The call does not pass through kernel governance, but
everything inside the send tool applies. The call must end the turn: `reply`, or `send` with `end: true`. An agent
with a `turn_end` and no receive API of its own gets the `inbox` receive API, one turn per message. Left out, nothing is sent, as with no `turn_end`.

```yaml
spec:
  turn_end:
    params:
      end: {call: send, with: {to: reviewer, end: true}}   # pass the answer to reviewer
      error: {call: reply}                                 # tell the agent that asked that this one failed
      max_turns: 6
```

Another plugin can compute the call from the turn (`ctx` holds the outcome, the sender and the error), and refuse a
setting in its `check`, which `mas-ctl validate` runs with each agent's view. The contract is
`mas.runtime.contracts.turn_end`; a plugin registers under type `turn_end` in a `library.yaml`, like a send API.

`with` holds the tool's own arguments; the inbox adds `message` (the turn's answer, or on an error the text `<agent>
failed: <error>`) unless `with` sets it. `send` with no `to` goes to the agent's one address, as the tool does; with
no address it ends the turn naming no one. `reply` answers whoever sent the message that started the turn. In a turn
the user started, a call that answers the user (`reply`, or a `send` to `user`) is not made: the turn's result is
already that answer (event `turn_end.skipped`, reason `answered`). A call made for an error carries the header
`x-mas-turn-error` with the agent's name; a turn that message starts makes no error call of its own (its failure,
or its request past the bound, is raised), so an error never starts another error. A call that is refused (a peer
that is unavailable) fails the turn. The sender records its termination when its send succeeds, whatever the
transport.

The bound: `max_turns` (an integer of at least 1) is how many turns one request runs at this agent and `max_s` (a
positive number) how long since it reached this agent. Both are read when the request reaches the agent again: past the bound no turn runs: the agent fails with
an error that holds the last message, and that goes the `error` path. With no `error` call the failure is raised. A
delegation is not cut by the bound. Two optional settings bound delegations, and are left out by default: `max_delegations` (an integer of
at least 0) is how many answers one turn may wait for at once (its fan-out; `0` makes the agent delegate nothing), and `max_depth` (an
integer of at least 1) how many delegations may lead to one of its turns (counted where the turns run in one process). Past either, the
delegation is refused with its `[send]` error and the model reads why.

Each agent with a `turn_end` records a `turn_end` event per turn, with the outcome `reply` (a termination to the
user, or a delegation's answer), `send` (a termination to an agent or to no one), `no_send` or `error`, or the bound
reason `round_limit` or `deadline`. A termination carries the id `turn-end:<trace>:<agent>:<turn>`, kept in the
inbox checkpoint with the request rounds and the time each request has spent at the agent, so a turn replayed after
a restore sends once and counts once against the bound.

The user's input runs as a turn of the entry agent's inbox in `mas-ctl run-mas` and `mas-lab benchmark run`. Its
trace id is made from the session, the agent and the user turn number, so a replayed user turn sends nothing twice.
A turn that waits for a human makes no turn end call. It ends once the operator's answer carries it on, in its own
agent's inbox, and makes its turn end call then. In `mas-ctl run-mas` the operator answers a hold of any agent of the
run.
`mas-ctl chat` and `tui` run one agent, with no one to hand the token to: `turn_end` is not read there. A request to
an agent a run serves over A2A does not go through its inbox yet.

**Each agent writes its own.** `spec.turn_end` is a setting of the agent, in its own file. A ring of agents that
pass a message round is one topology, and the same line in each agent:

```yaml
# topology in the MAS: {kind: ring, params: {directed: true}}
# in each agent
spec:
  turn_end:
    params:
      end: {call: send, with: {end: true}}
      error: {call: send, with: {to: user, end: true}}   # the bound, or a failure, is told to the user
      max_turns: 3
```

Each agent reaches one agent, so its `send` with no `to` goes there: the last hands its answer to the first. Nothing
else stops a ring (unless an agent decides to exit itself, for example with a `send` to `user`), so `max_turns` or
`max_s` is required: each agent runs at most 3 turns of the request. When the request reaches the first agent once
more, no turn runs there: that is an error, and the `error` call tells the user. A
pipeline passes the answer down, and its last agent answers the user (`end: {call: send, with: {to: user, end: true}}`).

`mas-ctl validate` checks each agent's `turn_end` against what every agent of the MAS reaches. The call must be a
tool of the send APIs the agent's spec names, or `reply`. A `to` must be `user` or an address the agent reaches, and
not the agent itself. A `send` with no `to` from an agent that reaches several agents (a two-way ring of three, a
`full_mesh`, the hub of a `star`) is refused: name `to`, or make the topology directed. When the call goes round a
cycle back to the agent (a named `to` is its first hop), `max_turns` or `max_s` is required. See `docs/design/turn-end-tokens.md`.

### Transport

_Used by:_ `spec.transport`

Declares how agents communicate within the MAS. The schema accepts this block. `mas-ctl run-mas` does not read it in this release. Delegation runs in-process by default (the library default `agent_comm` plugin). A Flavour's `bind` links agents to infra rows. The Flavour's leftover `agent_comm` block is accepted and read by nothing.

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `type` | `"local"` \| `"agent-remote"` \| `"agent-local"` | `"local"` | Communication type. |
| `mode` | `"local"` \| `"remote"` | `"local"` | High-level comm mode. |
| `emulation` | `boolean` | `true` | When `true`, delegation uses in-process function calls, with no HTTP. |

**Example:**

```yaml
transport:
  type: local
  emulation: true
```

---

### Framework

_Used by:_ `spec.framework`

Selects the framework adapter that wraps the native runtime. The lab infers the runner from `default_adapter` unless you override it at execution time.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `default_adapter` | `"native"` \| `"langgraph"` \| `"autogen"` \| `"crewai"` | `"native"` | Framework adapter id. `native` is the direct OSS kernel. `langgraph`, `autogen`, and `crewai` are reserved for wrappers that do not ship in this release. |

---

### MemoryStores

_Used by:_ `spec.memory_stores`

Named paths to shared memory store artifacts. All fields are optional strings. The lab validator checks that the files exist. The runtime does not load them in this release.

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `episodic_ref` | `string` | `""` | Path to the episodic memory store artifact. |
| `semantic_ref` | `string` | `""` | Path to the semantic memory store artifact. |
| `procedural_ref` | `string` | `""` | Path to the procedural memory store artifact. |

---

### Telemetry

_Used by:_ `spec.telemetry`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `path` | `string` | `""` | Path to the event log file (JSONL), relative to `mas.yaml`. |

`mas-ctl run-mas` does not read this block in this release. Set where events go with a Control's `observability`, Flavour `bind.events`, or `--control`. Leftover Flavour `observability` and `telemetry` are unread.

**Example:**

```yaml
telemetry:
  path: ./traces/events.jsonl
```

---

## Topology, workflow, and routing

Three related ideas are often confused:

| Term | What it is | Where it lives | Example |
|------|------------|----------------|---------|
| **Topology** | Which agents exist and how they relate (team shape). | `spec.agency.agents`, overlay patches | design-space Exp 1.2 sweeps five overlays (`topo-linear-pipeline`, `topo-moderator-broker`, `topo-parallel`, `topo-supervised`, `topo-verifier`) |
| **Workflow** | Entry agent, nodes, and allowed delegation targets. | `spec.workflow` | Declares the delegation graph. It defines no `workflow.type` strategy. |
| **Routing logic** | Per-message decisions inside a turn: which tool or delegate comes next. | LLM, delegation tools, agent prompts | The moderator reads the user message and chooses `schedule_agent` or `itinerary_agent`. |

The workflow declares the entry agent and the delegation tools available. Three modes exist in one user turn:

- **LLM-directed:** the entry agent chooses among its declared `delegates_to` peers.
- **Deterministic linear:** the entry agent uses `design_pattern: deterministic_linear`. It calls its peers one after another with no LLM routing decision. Each peer after the first receives the task and the previous peer's answer.
- **Parallel:** the entry agent's model calls several `delegate_to_<id>` tools in one batch of parallel tool calls, or the entry agent uses `design_pattern: deterministic_parallel` to send every peer the same task in one batch.

Routing logic is what happens inside the moderator's turn when it picks the next move, such as "a transport question, so delegate to `schedule_agent`". Routing is per message and per LLM step.
The embedded MAS workflow declares `entry`, `nodes`, and `delegates_to`. A node's `dispatch` is deprecated and ignored. Explicit sequential `edges` exist only in the standalone `Workflow` manifest below.

Overlays change the graph or the entry agent's design pattern without editing the base agent manifests.

### Topology in paper labs

[`labs/design-space.lab/02-topologies/`](https://github.com/ioc-project/mas-lab/tree/main/labs/design-space.lab/02-topologies) varies topology only through scenario overlays. This is `topo-moderator-broker`:

```yaml
spec:
  target:
    kind: MAS
  patch:
    workflow:
      entry: moderator
      nodes:
        - id: moderator
          delegates_to: [schedule_agent, itinerary_agent, concierge_agent]
        - id: schedule_agent
        - id: itinerary_agent
        - id: concierge_agent
    agents:
      moderator:
        design_pattern:
          type: react
          config:
            max_steps: 10
```

### Workflow execution in OSS

| Pattern | ctl behaviour |
| --------- | --------------- |
| Dynamic delegation | Default multi-agent mode. The entry agent runs the session, and the LLM uses delegation tools. |
| Parallel fan-out | The entry agent's model chooses parallel tool calls, or the entry agent uses `design_pattern: deterministic_parallel`. Parallel tool-call batches run concurrently on the async engine path (`ainvoke` / `afeed`). The sync path drains the same batch sequentially. |
| Fixed sequence | The entry agent uses `design_pattern: deterministic_linear` (or `deterministic_parallel` / `deterministic_single`, `state_machine` for a table of states, or `moderated_rounds` for rounds a decider closes and a group confirms). The embedded MAS workflow has no `edges`. |
| Single agent | The `topo-single-agent` overlay gives one generalist and no inter-agent workflow. |

### Concurrency model

The runtime is synchronous by default. Single-agent CLI chat, unit tests, and the benchmark harness call `invoke`, `feed`, and `run_turn`.

**Many sessions in one process.** Each conversation is its own session object, with its own kernel and chat buffer. A service can run those sessions on separate threads, on one event loop (`arun_turn`), or on one loop per thread. A test runs eight sessions each way.

A2A `message/send` uses `contextId` as that session id. Pass it to continue a conversation. Omit it and a new conversation starts. A second message on the same `contextId` waits in a queue until the current turn finishes. Every `contextId` gets its own runtime, built again from the agent's manifest: its own kernel, context and engine. Conversations therefore run in parallel and share nothing, and each remembers its earlier messages. For a `run-mas` agent a conversation is a new copy of the whole MAS, wired like the run. A listener keeps at most 1024 conversations open and refuses a further new `contextId`. An agent started with an injected engine cannot be rebuilt, so it serves one conversation.

The LLM cache file, when you turn the cache on, is shared on purpose: the same prompt replays the same answer, so runs compare. Do not put the session id in the cache key. Pass your own `contextId` when you need a stable conversation id. The `llm_scheduler` limiter is also shared, so one process can keep a rate limit.

**Inside one session.** Concurrent fan-out uses the async twins (`ainvoke`, `afeed`, `arun_turn`, `adelegate`, `aspawn`) on one cooperative event loop. Fan-out means parallel tool calls and concurrent `spawn_subagent`. CLI chat waits for one turn to finish before the next line. A2A send queues. `run_turn` is the inner exclusive runner used by CLI and tests.

LLM providers must implement `achat_completion` as the async twin of `chat_completion`. A missing implementation fails at plugin load. The runtime does not run it on a worker thread: one session's fan-out stays on one event loop (`SpawnLedger`, `InProcessCommBus`).

A plugin tool sees the same thing wherever it runs: a frozen `ToolCallContext` (session, agent, user, turn, a copy of the spec). It cannot reach or change run state, so running it inline, in a thread or elsewhere gives the same result in the same order; only timing differs. Write a new tool as `async def on_execute_tool` (or `async def execute`). That one method is enough. A `def on_execute_tool` still works for existing plugins: the engine may run it in a worker thread by default. `on_aexecute_tool` still wins when present. That placement is set in the RuntimeEngine manifest, not on the tool: `engine.tool_worker` (`thread`, the default, or `inline`) and `engine.tool_concurrency` (default none: only the size of the batch limits it). A tool that must read or change session state (the skill tools) declares `kernel_state = True`; it gets the live ctx and always runs inline in the kernel.

OSS has no `WorkflowContract.register_impl()`. Topology and workflow are declarative YAML. ctl composes and runs them.

**Stateful governance** is separate from topology. A plugin that extends `Stateful` keeps declared fields in the checkpoint. [`lifecycle-control.lab`](https://github.com/ioc-project/mas-lab/tree/main/labs/lifecycle-control.lab) stacks budget caps, guardrails, and HITL (human in the loop approval). See [governance.md](governance.md) and the [contracts reference](../references/contracts.md#governance-oss). Call ceilings are the `budget` plugin (leftover `spec.budget` becomes `budget@v1` at load).

---

### What each agent receives

The MAS manifest is shorthand. `mas-ctl` compiles the next hops of each agent into its own spec, and the runtime reads only that:

```yaml
spec:
  communication:          # how this agent reaches others: its next hops
    peers:
      - id: billing       # declared; the running spec may mark it `enabled: false`
      - id: outage
```

`mas-ctl` also copies the ids of all the agents of the MAS into `spec.agency.agents` of each agent, and gives an agent that names no model the MAS's model. `mas-ctl compile` writes all of this into the compiled agent, so the file shows what the run uses.

An agent started alone sees only these next hops. A declared peer can be unavailable: an operator or the circuit
breaker takes it out of the running spec (`disable_peer`), the model is no longer offered `delegate_to_<id>`,
and governance blocks a call to it as *unavailable*. A peer that is not declared is blocked as *undeclared*.

An agent does not need the MAS manifest or the compile step to run. Write `spec.communication.peers` in its own manifest and run it alone (`chat`, `tui`, `serve`). The spec names the peers and nothing about how to reach them: no protocol, no url. The [Flavour](flavour.md) maps each peer to infra rows with `bind.agents.<peer>` (a chain, or an endpoint row with a url), and the runtime links the agent to them. A declared peer the Flavour binds nothing for is reported in a warning and is not offered to the model.

```yaml
# agent: triage
spec:
  communication:
    peers: [billing, outage]
---
# flavour
spec:
  bind:
    agents:
      billing: {agent_comm: [desk-node], usage: connect}
      outage: {agent_comm: [outage-server], usage: connect}
```

Who receives the user message (`workflow.entry`) and channels stay in the MAS manifest.

## Standalone workflow manifest (`kind: Workflow`)

Apps embed the workflow under `MAS.spec.workflow`. The standalone `kind: Workflow` manifest (`apiVersion: workflow/v1`) describes a workflow as a separate document with explicit routing edges.

In this release it is a schema only. `mas-ctl validate` and the controller check it. No MAS field references a Workflow document, and `mas-ctl run-mas` does not execute `edges` or `condition`. For a runnable fixed flow, use `MAS.spec.workflow` with a deterministic design pattern.

### Top-level fields

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `apiVersion` | `string` | yes | Must be `workflow/v1`. |
| `kind` | `string` | yes | Must be `Workflow`. |
| `metadata` | object | yes | May be empty; `name` and `description` are optional. |
| `metadata.name` | `string` | no | Workflow identifier. |
| `metadata.description` | `string` | no | Human-readable description. |
| `spec` | object | yes | Workflow body. |

### `spec` fields

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `entry` | `string` | `""` | ID of the entry agent. It receives the initial user prompt. |
| `nodes` | `WorkflowNode[]` | `[]` | Agent nodes. Same shape as [`WorkflowNode`](#workflownode), without `role`, `dispatch`, and `description`. |
| `edges` | `WorkflowEdge[]` | `[]` | Explicit routing edges. See [`WorkflowEdge`](#workflowedge). |
| `context_schema` | `object` | `{}` | Optional JSON Schema fragment describing shared context keys. |

### WorkflowEdge

_Used by:_ `spec.edges[]`

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `from` | `string` | **yes** | — | Source node ID. |
| `to` | `string` | **yes** | — | Target node ID. |
| `condition` | `string` \| null | no | `null` | Optional routing condition expression (not evaluated in this release). |
| `label` | `string` | no | `""` | Human-readable label describing when this edge fires. |

**Example:**

```yaml
apiVersion: workflow/v1
kind: Workflow
metadata:
  name: research-flow
spec:
  entry: moderator
  nodes:
    - id: moderator
      agent: moderator
      delegates_to: [researcher]
    - id: researcher
      agent: researcher
  edges:
    - from: moderator
      to: researcher
```

Schema source: `GET /api/schemas/workflow`

Topology-switching overlays replace `spec.patch.workflow` or `spec.patch.agents`. Experiments declare scenario overlays: [experiment.md](experiment.md). Patch files, target selectors, and grouped overrides: [overlay.md](overlay.md).

---

## Schema source

```bash
# From installed package
python -c "from mas.lab.schemas.paths import runtime_schema_dir; print(runtime_schema_dir() / 'mas.schema.yaml')"
python -c "from mas.lab.schemas.paths import runtime_schema_dir; print(runtime_schema_dir() / 'workflow.schema.yaml')"

# From Web UI / controller (default port 8090)
curl http://localhost:8090/api/schemas/mas
curl http://localhost:8090/api/schemas/workflow
```

---

## See also

- [Agent manifest](agent.md)
- [Tutorial: creating a MAS](../tutorials/02-creating-a-mas/README.md)
- [Standalone workflow manifest](#standalone-workflow-manifest-kind-workflow)
