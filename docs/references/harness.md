# Harness

A **harness** here is a third-party agent runtime, such as a coding agent. A MAS Lab agent can be run by one instead of by
the native loop.

The native MAS Lab loop is the default executor of every agent. A harness is an **alternative executor, chosen in the
Flavour**. The Agent spec does not change and says nothing about harnesses: it stays pure logic (name, description, model,
tools, and so on). The same agent runs natively or through a harness by changing the binding only.

Three questions, each answered in its own place:

| Question | Answer | Where |
| --- | --- | --- |
| Who owns the logic? A **member** of this MAS, or a **dependency** (we need it, someone else owns it)? | This version: a member. Dependencies (`spec.dependencies`) come in a later stage. | the MAS and Agent spec |
| Is the harness already deployed (**attached**) or do we deploy it (**managed**)? | This version: attached. | infra: an `Application` endpoint with `usage: connect`; managed will be a `ServiceBundle` service |
| How is it wrapped (native A2A, agentbridge, stdio)? | Not here: an A2A endpoint is attached as it is. | a service provider plugin, later |

## The three sources of a member

An agency list holds one kind of thing: **members**. A member is a named participant that can be called at an address. An
entry says where the member comes from with exactly one of three fields, and the schema checks that:

| The entry | Who hosts the member | Run by |
| --- | --- | --- |
| `ref: ./planner.yaml` | we host the logic: an Agent spec | MAS Lab, natively (or a harness, if the Flavour binds one) |
| `endpoint: claude-code` | someone else hosts it, at the infra `Application` row `claude-code` | the agent that already runs there, called as it is |
| an inline Agent | we host the logic, written in the MAS | MAS Lab, natively |

`endpoint:` says who hosts the member and how we call it. The Flavour binding `bind.agents.<id>.harness: <row>` says something else:
serve a MAS Lab front (listener, Controls, identity, events) in front of that row. For a member with `endpoint:`, the binding
usually names the same row. There is no rule that a row with the same name as the member is used: say `endpoint:`.

An `endpoint:` that names no `Application` row is an error: `mas-ctl validate` and `mas-ctl compile` name the entry, list the infra
files they searched, and say how to fix it (add the row, or give the entry a `ref`). An entry with none of the three fields is a
schema error. `mas-ctl compile` prints one `member` line per entry.

## Example: a planner and Claude Code

```yaml
# team.yaml: the planner is ours, the coder is Claude Code
kind: MAS
metadata: {name: team}
spec:
  agency:
    agents:
      - {id: planner, ref: ./planner.yaml}
      - {id: coder, endpoint: claude-code}   # no Agent spec: Claude Code hosts it
```

```yaml
# infra
kind: Application
metadata: {name: app}
spec:
  endpoints:
    claude-code: {protocol: a2a, url: "http://localhost:9000", usage: connect, description: "Claude Code, writes code"}
    coder: {protocol: a2a, url: "http://localhost:9100", usage: listen}   # where MAS Lab's front for coder listens
```

```yaml
# flavour.yaml
kind: Flavour
spec:
  bind:
    agents:
      coder: {harness: claude-code}
```

`planner` runs natively. `coder` is Claude Code, behind a small front that MAS Lab serves: `mas-ctl serve coder --infra-ref app.yaml
--flavour flavour.yaml` (a name, not a file). The front is an ordinary served agent: listener, Controls, events and identity are MAS
Lab's, and a task goes to Claude Code through the `a2a-harness` [agent loop](agent-loop.md). Its card has the name `coder` and the
`description` of the `claude-code` row (or "agent run by the harness claude-code" when the row has none).

The `claude-code` row is an **A2A address**. Claude Code does not serve A2A by itself, so the row must name something that
speaks A2A in front of it, for example the AGNTCY agentbridge with its Claude Code profile. This version attaches to such a front
that already runs. MAS Lab starting it, or being that front itself, comes later (below).

`mas-ctl compile team.yaml --flavour flavour.yaml` prints, among others:

```
# member planner: Agent spec ./planner.yaml, run natively
# member coder: endpoint, Application row 'claude-code' (attached), run behind our front by a2a-harness on 'claude-code'
# harness: agent coder (external, no Agent spec) -> endpoint claude-code (attached) -> loop a2a-harness at http://localhost:9000; fields applied: name, description (from the endpoint row)
```

## The same agent, native or in a harness

An agent that has an Agent spec can also be bound to a harness, to compare the native agent with the real tool. The spec does not change: the Flavour
chooses. `mas-ctl serve coder.yaml --flavour flavour.yaml` then serves the file's agent with the harness as its loop. A harness runs its own
loop, so most of the spec does not reach it, and `compile` says which fields are applied and which are not:

```
# harness: agent coder -> endpoint claude-code (attached) -> loop a2a-harness at http://localhost:9000; fields applied: name, description; not applied: instructions, model, tools, skills, permissions, limits, loop
```

The list comes from one table in `mas.ctl.harness.attach` (`HONOURED`, by endpoint protocol), so a later kind of harness adds one row.
With no Agent spec there is nothing to ignore, so the line has no "not applied" list.

## Errors

- `mas-ctl serve NAME`, where NAME is no file, needs a harness bound to NAME (the front's endpoint comes from that binding); otherwise it stops and says so.
- A bound name that is not an `Application` endpoint is refused, naming the agent; the message says a managed service comes in a later
  stage. The endpoint must be `usage: connect`, `protocol: a2a`, with a `url`.
- An agent that has its own `spec.loop` and is bound to a harness is refused: one executor per agent.
- `chat`, `tui`, `run-mas` and the lab refuse an agent bound to a harness: like `spec.loop`, only `serve` hosts it today.
- `bind.agents.<id>.harness` may sit beside an agent-keyed `Application` row; any other `bind.agents.<id>` entry may not.

## What is not done yet

- **Managed**: a bound `ServiceBundle` service that ctl checks and deploys before the agent is served; a sandbox for a started
  process; an `agentbridge` service provider with tool profiles.
- **MAS Lab as the front of a tool** (no separate bridge): an `agent_loop` plugin that drives the tool directly, served by the usual
  exposures (A2A, SLIM, agentbridge-stdio), in this process or in a second MAS Lab started as a service.
- **Other kinds of harness** (a coding tool behind agentbridge) with their own rows in the applied-fields table.
- **Dependencies and observation**: `spec.dependencies` of a MAS, per-tool telemetry, a directory record.
- The endpoint is not probed: an unreachable harness fails on the first task.
