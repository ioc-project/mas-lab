<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# budget — GovernancePlugin

| Field | Value |
|-------|--------|
| **ID** | `budget@v1` |
| **Alias** | `budget` |
| **Kind** | governance |
| **URN** | `mas.gov.budget` |
| **Implementation** | `BudgetPlugin` in `mas.library.standard.plugins.governance.budget` |
| **Manifest keys** | Control `spec.governance` |

Stops a run once it has made `max_llm_calls` LLM calls or `max_tool_calls` tool
calls. The kernel counts every call that runs (the `accounting` map, kept in a
checkpoint); the plugin holds no count of its own and only compares. A field left
unset has no limit. A call another plugin blocked, or one a human has not yet
approved, is not counted. A MODIFY call runs, so it is counted. A call judged
again under the same correlation id (after an approval) is counted once. The
history summarizer and a retry after a truncated answer are LLM calls too: they
are counted and refused at the ceiling, without running the governance chain on
them.

| Field | Type | Default | Description |
|---|---|---|---|
| `max_llm_calls` | integer ≥ 0 | unset | Maximum LLM calls in a run. |
| `max_tool_calls` | integer ≥ 0 | unset | Maximum tool calls in a run. |
| `on_exceeded` | `terminate` \| `respond` | `terminate` | What the run does at the ceiling (below). |

`on_exceeded: terminate` ends the run with the reason `budget exceeded: N of M LLM
calls used` (or `tool calls`). `on_exceeded: respond` is what Agent `spec.budget`
always did: the call is not made, the client is answered `Budget exceeded: max LLM
calls reached.` (or `Budget exceeded: max tool calls reached.`) and the run goes
on, so every later turn gets the same answer; the summarizer fails with
`history summarizer: LLM call budget exceeded (spec.budget.max_llm_calls)`. A
`respond` ceiling is enforced by the live LLM engine; an engine that is not the live
engine (a scripted or simulated one) does not answer it, so use `terminate` there.

```yaml
apiVersion: control/v1
kind: Control
metadata: {name: capped}
spec:
  governance:
    - budget: {max_llm_calls: 50, max_tool_calls: 100}
```

It replaces the deprecated Agent `spec.budget`. A leftover `spec.budget` is turned at
load into a separate `respond` ceiling with the same numbers (`mas-ctl validate`
warns once). It is not put in the governance chain: the default policy
(`hitl_on_tool`, the profile) keeps running, and the ceiling still applies when
governance is off for the run. A `budget` named in `spec.governance` and
`spec.budget` are two independent ceilings. If `budget@v1` is not installed, load
fails: a ceiling must not silently stop applying. Values `spec.budget` always took
are kept (`true` allows one call, `3.0` three, `2.5` three, a negative number none;
a warning is logged once); a value that is not a number fails at load. Move the
ceilings onto a Control and drop `spec.budget` from the Agent. The field itself goes
in a later major version once no shipped overlay still sets it.

Counting happens where the kernel admits a call, so a call answered from the LLM
cache counts, which `spec.budget` did not do before. The count is kept per agent
and survives a checkpoint load; an in-process backtrack does not give real calls
back.

It passes every other operation, so it chains with other governance plugins;
order on a transition is `priority`. The kernel counts; this plugin decides.
See [State maps](../../../../../../../docs/references/snapshots.md#state-maps).
