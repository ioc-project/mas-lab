<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- `mas-ctl compile POLICY [--out DIR] [--check]` compiles one team policy (`schema: team-policy/v1`: who may delegate or send to whom, the budget slice of each delegation, ordered and approved steps) into the `machine/v1` tables, `carries:` and `communication.peers` of every agent, the same bytes for the same document (off unless given a policy; nothing in the runtime or kernel changes; `--check` exits 1 when the folder is missing, changed or stale); the `policy_compiler` kind (plugin `team`) is certified by a kit (PC-01 to PC-10) that holds the compiled team to `mas-ctl verify --mas` (WM-1 to WM-4) and drives its tables with the policy's own facts, with a mutant compiler per rule (see `docs/references/policy-compile.md`); the verify tests of `ctl` and `testkit` no longer collide on the plugin module `planner_budget` in one pytest process.
