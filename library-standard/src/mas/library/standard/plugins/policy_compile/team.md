<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# team — one team policy as the tables of every agent

| Field | Value |
|-------|--------|
| **ID** | `team` |
| **Type** | `policy_compiler` |
| **URN** | `mas.policy_compiler.team` |
| **Implementation** | `TeamPolicyCompiler` in `mas.library.standard.plugins.policy_compile.team` |
| **Parameters** | none |

Reads one team-level policy (`schema: team-policy/v1`: agents and what the host funds them with, delegations with the slice of tokens that goes with each, plain sends, steps that follow other steps and may need an approval) and writes, for each agent, a budget table, a workflow table and a `policy.yaml` with its `communication.peers`, plus a `team.yaml` with the digest of every file. The same document gives the same bytes. A ring of agents that wait for each other, tokens that are not there, a key it does not know and anything else it does not understand are refused by name. Run it with `mas-ctl compile POLICY [--out DIR] [--check]`; certify it with `mas-ctl verify --plugin policy_compiler team`. What is written, what is checked and the limits: [Team policy compilation](../../../../../../../docs/references/policy-compile.md).
