<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Team policy compilation

A team has rules that belong to no single agent: who may delegate or send to whom, how many tokens go with each
delegation, in what order the work goes and which step needs a person's approval. Written agent by agent they drift
apart. Written once, as one small document, they can be **compiled**: `mas-ctl compile` turns the document into the
`machine/v1` table of each agent, the `carries:` that join the tables across agents and the `communication.peers` each
agent may send to. The compiler is a `policy_compiler` plugin (`team`); like a policy importer it is an untrusted
generator, so what it writes is read by the loader a hand-written table goes through and the team it writes is held to the
whole-team checks of `mas-ctl verify --mas` (see [Verify a spec](verify.md)).

```
team policy (YAML)  ->  mas-ctl compile  ->  per agent: tables + carries + peers  ->  mas-ctl verify --mas
```

Off unless you ask: no agent spec, checkpoint or `mas-ctl verify` reads a policy on its own, and nothing in the runtime
or the kernel changes. There is no environment variable and no setting: the document is all it reads, and the same
document gives the same bytes.

```bash
mas-ctl compile research.policy.yaml                 # writes research.compiled/ beside the policy
mas-ctl compile research.policy.yaml --out DIR       # writes DIR
mas-ctl compile research.policy.yaml --out DIR --check   # writes nothing; exit 1 when DIR is not what the policy gives
```

`--check` is for CI: it names each file that is `missing`, `changed` or `stale` (written by an earlier compilation and no
longer produced, for example after an agent left the policy). Compiling again removes the stale files and nothing else.

## The document (`team-policy/v1`)

```yaml
schema: team-policy/v1
name: research_team
agents:
  planner: {funded: 900}     # tokens the host gives this agent, once
  researcher: {}
  reviewer: {}
delegations:                 # who may delegate to whom, with the slice of tokens that goes with it
  - {from: planner, to: researcher, slice: 300}
  - {from: planner, to: reviewer, slice: 100}
sends:                       # who may send to whom, without budget (a message that is not waited for)
  - {from: reviewer, to: planner}
steps:                       # the order of the work, across agents
  - {id: research, agent: researcher}
  - {id: review, agent: reviewer, after: research}      # `after`: a step or a list of steps
  - {id: sign_off, agent: planner, after: [review], approval: {role: manager}}
```

Names are lower case letters, digits and underscores. The order of the keys of a mapping does not matter; the order of
`steps` does (it numbers the steps a message announces).

## What is written

For each agent `NAME/`:

| File | What it holds |
|------|---------------|
| `budget.machine.yaml` | The tokens the agent holds, hands on and spends. Funded once by the host (`fund`); each delegation it makes sends a slice (`carries: slice`, on `delegate`) and each one it receives takes a slice (on `granted`). The property `nothing_is_created_or_lost` states that what is held, handed on and spent equals what was funded and received. Only for an agent that is funded, delegates or is delegated to. |
| `workflow.machine.yaml` | The steps the agent runs. A step begins only once the steps it follows are done: its own agent's by their state, another agent's by what was heard in the carried `done` (a symbol that names the step). A step with an `approval` is done only by `approve_STEP`; finishing it leaves it awaiting, and `reject_STEP` sends it back. A step that another agent follows is announced (`announce`) once, after it is done. Only for an agent that runs a step. |
| `policy.yaml` | `communication.peers` (and `send_api` when the agent only informs, so it does not wait), the numbers the host feeds the budget table (`budget.total`, `budget.slices` by recipient) and the role that approves each step (`approvals`). |

and `team.yaml` at the top: the digest of the document, the agents, the edges, the steps and the digest of every file.

The first two are `machine/v1` tables with properties in plain words, so a person can read what the compiler promised:
"The step review begins only once research is done", "The step sign_off is done only when a holder of the role manager
approves it". The slice sizes are numbers the host gives the table when it hands on (`slice_size`, the value in
`policy.yaml`), as in the [budget example](../examples/budget/README.md).

For the example above the planner's peers are `researcher` and `reviewer` (it waits for them), the reviewer's peer is
`planner` (it only informs), and the planner's `policy.yaml` says:

```yaml
communication: {peers: [researcher, reviewer]}
budget: {total: 900, slices: {researcher: 300, reviewer: 100}}
approvals: {sign_off: manager}
tables: [budget, workflow]
```

The worked example is `docs/examples/team_policy/`.

## What is refused, by name

A key it does not know, an empty document, a name that is not one, an agent that is not in the policy, a delegation
given twice or to oneself, a slice that is not a whole number of tokens, a step that follows itself or a step that is not
there, a step given twice, and two things no table can repair: a **ring** (agents that wait for each other, or steps that
follow each other) and **tokens that are not there** (an agent that hands on more than it is funded with and delegated).
The error names the construct and where it is, for example `delegations: 'ring' is in the policy, agents wait for each
other: a -> b -> a`.

An agent that delegates may wait for its peers' answers (the default send API), so a ring that includes an agent that
delegates is a ring of waits. An agent that only sends or announces gets `send_api: [{type: send, intents: [inform]}]`
and waits for nobody.

## How the compiler is certified

`mas-ctl verify --plugin policy_compiler team` runs the kit (PC-01 to PC-10). It does not read what the compiler wrote as
a promise:

* **PC-02, PC-03**: each table is read by the runtime's loader, is well formed and total, keeps its properties (each in
  words), and `team.yaml` lists every file with its digest;
* **PC-04**: the compiled team passes the checks behind `mas-ctl verify --mas`, run on the tables as the plugins of the
  agents ship them: WM-1 to WM-4 (budget handed between agents is conserved, messages whose order matters have one ordered
  sender, no ring of agents waits on each other); a result that is `violated` or `unproven` fails;
* **PC-05**: each agent may send to exactly the peers the policy allows and waits exactly when it delegates;
* **PC-06**: the tables are *driven* with the policy's own facts: each delegation hands on its slice and the receiving
  table takes it, the team's tokens stay what was funded, and a slice that is not held is refused;
* **PC-07, PC-08**: a step is refused before the steps it follows are done (with any one missing, across agents too) and
  accepted with all of them; a step that needs an approval is not done by finishing it, is not announced before, and the
  role is the policy's;
* **PC-09**: what it does not understand is refused and named; **PC-10**: the same bytes whatever the order of the keys,
  no environment variable read, no file written.

The kit's facts come from the documents of the compiler's own `EXAMPLES`, read by the kit itself. The kit is
mutation-tested: for each rule there is a compiler that breaks it in what it writes (drops a slice, reverses a delegation,
runs a step out of order, loses an approval, creates a ring of waiting agents, adds a peer nobody allowed) and the named
invariant turns red (`testkit/tests/test_policy_compiler_kit_catches.py`).

## Limits

* A table does not know who the recipient of a slice is: the recipient is the edge the host sends over, and the size is
  the host's `slice_size` for that edge (`budget.slices` of `policy.yaml`). The kit drives the tables with exactly those
  numbers; a host that feeds others is outside what is checked.
* The role that approves a step is the policy's, recorded in `policy.yaml` and in the `external` of the table (the input
  is fed by a holder of that role); that the host feeds `approve_STEP` only from such an answer is the host's, as for the
  imported policies (see [Policy and workflow import](policy-import.md)).
* A message carries the state of one table; the host sends a budget slice and a step announcement as separate messages.
* Walking a table caps a `nat` at its `check_bound`: the whole-team results are `bounded` and name the bound. A value
  of the carried `done` past the declared ones never arrives (the carrier refuses it); in a walk it stands for all of
  them, so the states behind a step of another agent are walked too.
* One delegation per pair of agents; an agent's delegations may differ in slice but a table hands on one slice at a time.
