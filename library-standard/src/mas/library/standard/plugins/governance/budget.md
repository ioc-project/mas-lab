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
calls, has used `max_tokens` tokens or `max_cost_usd` dollars, or has run
`max_session_s` seconds. The kernel counts every call that runs (the `accounting` map, kept in a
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
| `max_tokens` | integer ≥ 0 | unset | Maximum total tokens (prompt plus completion) the model calls of the run used. |
| `max_cost_usd` | number ≥ 0 | unset | Maximum cost in US dollars of the model calls of the run. |
| `max_session_s` | number ≥ 0 | unset | Maximum wall-clock seconds of the session. |
| `on_exceeded` | `terminate` \| `respond` | `terminate` | What the run does at the ceiling (below). |

### Tokens and cost

The kernel adds up the `usage` each accepted model reply reports (`prompt_tokens`,
`completion_tokens`, `total_tokens`; a missing total is the sum of the other two) in
the same accounting map as the call counts, so it survives a checkpoint. The
plugin compares at the next LLM call: the call that crosses the limit completes,
every later LLM call is refused with `budget exceeded: N of M tokens used`
(`budget exceeded: $S of $M used` for cost). The reason holds only counts and
amounts, never an argument, a prompt or a reply. Tool calls are not refused by a
token or cost limit; they are what the next LLM call would follow.

- A reply with no usage (some providers, a scripted engine) adds nothing, so a token
  limit cannot see it.
- Tokens are what the model calls the engine made reported. A call the engine makes
  itself outside the reply path (the history summarizer) is counted as a call, but
  its tokens are not added.
- A reply answered from the LLM cache carries the usage of the call that was cached, and
  adds it, as it counts as a call.
- Cost needs a price. It is taken from the model catalog's pricing, or the infra
  `models.generation.pricing` override (see [infra manifests](../../../../../../../docs/manifests/infra.md)),
  and counts cached input at the cached rate. A model with no known price adds no
  cost, and once such a call has run a `max_cost_usd` limit cannot be checked: the
  next LLM call is refused with `budget cannot check max_cost_usd: N LLM calls had no
  known price`, instead of passing without a check. Without a `max_cost_usd`, an
  unpriced call is no problem.

### Session time

`max_session_s` counts from the moment the plugin is built, which is when the
session's governance is built (a MAS builds every agent's governance at its start).
It is read at each LLM or tool call: a call already in flight is not interrupted
(use `proxy.timeout`, a tool's `timeout_seconds` or `engine.timeout` for that), and
every later LLM or tool call is refused with the reason
`session-limit:time: the session reached its time limit of N s`, which ends the run
with `TERMINATE`. A run restored from a checkpoint starts a new clock. With `respond`,
the client is answered `Budget exceeded: session time limit reached.` instead.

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
