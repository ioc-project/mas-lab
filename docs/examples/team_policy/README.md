<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Team policy: one document, the tables of every agent

`research.policy.yaml` says, for a team of three: the planner is funded with 900 tokens and delegates 300 to the
researcher and 100 to the reviewer; the research comes first, the review follows it, and a manager signs the work off.

```bash
mas-ctl compile docs/examples/team_policy/research.policy.yaml     # writes research.compiled/
mas-ctl compile docs/examples/team_policy/research.policy.yaml --check   # exit 1 if research.compiled/ is stale
```

`research.compiled/` is what the command wrote and is kept in the repository so a change of the compiler shows in a
diff (a test compares it with a fresh compilation):

- `NAME/budget.machine.yaml`, `NAME/workflow.machine.yaml`: the tables of each agent, with `carries:` that join them;
- `NAME/policy.yaml`: the peers of the agent, the numbers its host feeds (funding, slices) and the approving roles;
- `team.yaml`: the digest of the policy and of every file.

To check the team the compiled tables make, ship each agent's tables beside a plugin of the agent (`module.machine.yaml`,
or `machine.yaml` in the folder of a package) and run `mas-ctl verify --mas SPEC`: WM-1 to WM-4 report the budget
handed between agents is conserved, no message depends on an order nobody keeps, and no ring of agents waits on each
other. `mas-ctl verify --plugin policy_compiler team` certifies the compiler itself. See
[Team policy compilation](../../references/policy-compile.md).

Break the policy to see it refused by name: give the planner `slice: 901` (it hands on more than it holds), or add
`{from: researcher, to: planner, slice: 1}` (agents that wait for each other).
