<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Governance (`spec.governance`)

Live `spec.governance` is a set of **governance** plugins on a [Control](control.md). A plugin is a class that a library registers and a manifest names. Each governance plugin can allow, block, modify, or ask a human before a tool call or LLM call runs. It sees the result or error again when it comes back.
Write a set to stop undeclared or destructive tool calls. Also write one to require human in the loop (HITL) approval, or to set a recovery policy for engine errors.
Leftover Agent `spec.governance` is deprecated and still applied when no matching Control names governance. This page is not a YAML kind.

Minimal working chain. It blocks any tool the LLM call did not declare:

```yaml
spec:
  governance:
    - gov_no_undeclared_tool
```

- Entry syntax: [plugin-bindings.md](plugin-bindings.md).
- Schema: [`governance-binding.schema.yaml`](../schemas/runtime/fragments/governance-binding.schema.yaml).
- Developer contract: [runtime/docs/dev/contracts/governance.md](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/governance.md).
- Retries, circuit breaker, `error_policy` defaults, and logging: [reliability.md](../references/reliability.md).

---

## Chain

`spec.governance` is an **iptables-style chain**, not a list order. Plugins that attach to the same transition run in `priority` order (higher first, default 0; same-priority order is the plugin id). BLOCK stops the chain and returns that error. ALLOW passes control to the next plugin.
`spec.observability` differs: it is a sequence, and every plugin always runs.

Two hook points carry governance decisions:

- **Egress** runs before a call leaves the agent (`TOOL_CALL`, `LLM_CALL`). The egress chain can allow, block, or ask a human.
- **Ingress** runs when a result or an engine `ERROR` comes back, before it enters the agent's working memory.

| Layer | When | Who |
|-------|------|-----|
| Infra retry | Inside the LLM HTTP POST or tool invocation | Agent `spec.control.retry` (deprecated, still applied) |
| Circuit breaker | After infra retries on `unavailable` | Agent `spec.control.circuit_breaker` (deprecated, still applied) |
| Egress chain | Before the engine call (`TOOL_CALL`, `LLM_CALL`) | Plugins in `spec.governance[]` |
| Ingress `error_policy` | After `_end`, on engine `ERROR` | `retry_on_error` plugin, if installed |

Do not put retry budgets on the egress chain. Infra retry re-issues the same call. Ingress `error_policy.transient: retry` schedules a new envelope step, up to `max_gov_retries`. Engine retry defaults: [reliability.md](../references/reliability.md#defaults-bare-agent-no-overlay).

Without `error_recovery_plugin`, an `ERROR` follows `gov_ingress_profile` (default `PERMISSIVE`, which allows). The kernel does not interpret `error_policy`: it is the plugin's config. The recovery plugin is installed on the ingress chain. It is not a kernel slot.

---

## Shipped plugins

| Plugin | Role | Card |
|--------|------|------|
| `gov_no_undeclared_tool` | Egress BLOCK if the tool name was not in this LLM call's `tools` list. | [no-undeclared-tool.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/no-undeclared-tool.md) |
| `gov_skill_allowed_tools` (shortcut `skill_allowed_tools`) | Egress BLOCK of a tool outside the `allowed-tools` of the active skills, plus the skill tools. The agentskills.io spec defines `allowed-tools` as pre-approved tools (a permission grant); by default the lab treats it as informational, and this plugin, part of the hardened overlay, enforces it as a restriction (stricter than the spec). A skill with no list restricts nothing; unloading a skill lifts its part. Option `enabled: false` switches it off. From `library-skills`. | [Skills user guide](https://github.com/ioc-project/mas-lab/blob/main/library-skills/docs/user-guide.md) |
| `budget` | Egress TERMINATE when admitted LLM or tool calls reach the ceiling, when the tokens or dollars the model calls reported reach `max_tokens` / `max_cost_usd`, or when the session has run `max_session_s` seconds (reason `session-limit:time`). Reads the kernel accounting map. | [budget.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/budget.md) |
| `resource_limit` | Egress TERMINATE when the process (or a child it started) passes `max_rss_mb` of peak memory or `max_cpu_s` of CPU time, with the reason `resource-limit:rss` or `resource-limit:cpu`. `tool_max_cpu_s` and `tool_max_memory_mb` lower the limits of skill script subprocesses. Unset means no limit. | [resource_limit.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/resource_limit.md) |
| `gov_no_undeclared_peer` | Egress BLOCK if leftover `delegate_to_*` names a dest not in this agent's `delegates_to`. | [no-undeclared-peer.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/no-undeclared-peer.md) |
| `retry_on_error` | Ingress: `error_policy.<class>` maps to allow, retry, block, or skip. Egress always passes. | [retry-on-error.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/retry-on-error.md) |
| `backtrack_on_error` | Ingress: retries an identical engine error, then requests a session rollback once the repeat threshold is reached. Configure it with a `backtrack` stanza key. | [governance README](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/README.md) |
| `sample_governance` (alias of `sample`) | HITL before a tool call or before a tool result enters working memory. Also provides destructive-tool profiles. | [sample-governance.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/sample-governance.md) |

Any plugin registered as `type: governance` in a library manifest can join the chain. The schema checks only the shape (a bare id or a single-key map). An unknown id fails when the agent is built.

The default chain is empty (`[]`).

### Error recovery

`error_recovery_plugin` and `error_policy` can sit on any stanza, like `hitl_on_tool`. The parser flattens them and installs the named plugin on the ingress chain. The kernel never stores a plugin instance of its own.

```yaml
governance:
  - gov_no_undeclared_tool
  - gov_no_undeclared_peer
  - retry_on_error:
      error_recovery_plugin: retry_on_error
      error_policy:
        transient: retry
        unavailable: retry
        application: allow
        fatal: block
```

The `with-hardened` Control sets this up for you:

1. It names `gov_no_undeclared_tool`, `gov_no_undeclared_peer`, `budget` and `retry_on_error` in `spec.governance`.
2. The `budget` plugin is set to `max_llm_calls: 50` and `max_tool_calls: 100`.
3. Infra retry defaults to 4 LLM and 2 tool attempts. The circuit breaker is `standard:llm-proxy-hardened` (and `standard:tool-server-hardened`), not this Control.

Details: [reliability.md](../references/reliability.md#with-hardened). Every hardening lever, with how to turn it on and its default: [Hardening for production](../references/hardening.md#the-levers). `with-hardened` also lists `gov_skill_allowed_tools` as an optional row: it is on when library-skills is installed and skipped otherwise.

### Trace events

Each ingress or egress decision is a `kind: governance_decision` record in native `events.jsonl`. Typed failures also carry `failure_class`, `failure_code`, and `retry_attempts`. Infra re-attempts are logs on `mas.runtime.reliability`, not governance events. See [reliability.md § Logging](../references/reliability.md#logging).

---

## Stanza keys read by the runtime

Besides the plugin's own constructor arguments, the runtime reads these keys from any stanza in the chain. Each key applies to the whole agent.
When two Controls name the same plugin id, the later Control's config wins. When two stanzas in one parsed set set the same kernel field, the first in priority order wins.

| Key | Default | Effect |
|-----|---------|--------|
| `hitl_on_tool` | `false` | Ask a human before a tool call runs (egress). |
| `hitl_on_tool_result` | `false` | Ask a human before a tool result enters working memory (ingress). |
| `hitl_once_per_turn` | `false` | `false`: an approval covers the one call it was asked for. `true`: after one tool call is approved in a turn, later tool calls in that turn skip the prompt. The plugins still run, and a deny from any of them wins. |
| `hitl_mode` | `interactive` | Who answers HITL prompts: `interactive` (terminal operator), `auto_approve`, or `auto_deny`. A session with no operator (batch, `-q`, CI) and `interactive` refuses the hold (`BLOCK`); it approves only with an explicit `auto_approve`. |
| `hitl_responder` | unset | A mapping handed to the responder that `hitl_mode` names, as constructor arguments. Secret fields are SecretRef objects (`{secret: NAME}`); `mas-ctl` reveals them when it builds the responder. A key the responder does not accept is an error. Unset: the responder is built with no arguments. |
| `gov_policy_profile` | `BLOCK_DESTRUCTIVE` | Built-in policy for destructive tools: `PERMISSIVE`, `BLOCK_DESTRUCTIVE`, `HITL_DESTRUCTIVE`, `LOG_ALL`, `MODIFY_DESTRUCTIVE`, `TERMINATE_DESTRUCTIVE`, `SKIP_DESTRUCTIVE`, `BLACKLIST_DESTRUCTIVE`. |
| `gov_block_destructive` / `gov_trigger_destructive` | `false` | Turn the destructive-tool policy on. |
| `gov_ingress_profile` | `PERMISSIVE` | Ingress decision on engine `ERROR` when no recovery plugin is installed: `PERMISSIVE`, `RETRY_ON_ERROR`, `BLOCK_ON_ERROR`, `SKIP_ON_ERROR`. |
| `max_gov_retries` | `2` | Cap on governance-requested retries of one step. |
| `error_recovery_plugin`, `error_policy` | unset | Ingress recovery plugin and its policy table (see [Error recovery](#error-recovery)). |
| `backtrack` | unset | Config for `backtrack_on_error`: `repeat_threshold`, `max_backtracks_per_session`, `steps` (integers >= 1) and `on_cap_reached` (`hitl`, `terminate`, `stop_backtracking`). |

If no governance plugin is named, the runtime installs the `policy` plugin of `library-standard` with these keys (`hitl_on_tool`, `gov_policy_profile`, `gov_block_destructive`, `gov_ingress_profile`, `policies`); it is also the last ingress rule. The kernel only asks the governance judge.

Smallest HITL chain. A terminal operator approves each tool call:

```yaml
governance:
  - sample_governance:
      hitl_on_tool: true
```

Egress `BLOCK` on a tool call writes the policy reason as that call's tool
result and returns the agent to evaluate. The next model call is its own
envelope; it is not started from inside the blocked tool. In a parallel batch
each call is authorized on its own: a denied sibling goes back to the model as
its result, and the allowed calls still run. HITL and `TERMINATE` still stop
the batch.

Egress `BLOCK` on an operation that is not a tool call, such as the model call, has no
tool result to carry the reason. The turn ends cleanly with a recoverable boundary error
`GOV_BLOCK` whose message is the policy reason; the user gets no client response, the
ledger keeps no dangling row, and the session stays usable: the next user input starts a
fresh turn.

`hitl_mode: auto_deny` refuses the tool and ends the turn with that denial as
the user-visible answer. Optional steering is appended to the denial. `SKIP`
injects optional steering as the tool result and lets the model continue.
Walkthrough: [Tutorial 14](../tutorials/14-governance-hitl/README.md).

## Checking a HITL answer

A governance plugin that holds a call (`HITL`) can also check the answer before it takes effect. It adds an optional method:

```python
def evaluate_hitl_resolve(self, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None: ...
```

The kernel calls it after the human or the responder answered ALLOW (or SCHEDULE) for a held call, and before the call starts. `request` names the held operation (`context_data` has `op`, and for a tool call `tool` and `arguments`); `resolve` is the answer, including `operator_context`, where a responder can put a signature or token for the plugin to check.

- `None` (or no method): no opinion, the ALLOW stands.
- `BLOCK` (any deny verdict): the ALLOW is refused. The call does not start, and the kernel applies the same BLOCK as for a human refusal, with the plugin's reason as the tool result. Write a value-free reason: it reaches the model and the trace.
- An exception, or a verdict that is not `(decision, name, reason)`: `BLOCK`, with a fixed reason that carries nothing from the error.
- Chain: plugins are asked in chain order; the first deny wins and later plugins are not asked.

The hook sees egress holds only (tool calls and the other egress operations). It does not see `hitl_on_tool_result` holds.

### How far an approval reaches

By default an approval covers exactly the call it was asked for: the next tool call of the turn is evaluated again, and a plugin can hold it again. `hitl_once_per_turn: true` is the turn-wide choice (see the table above); there is no second switch. An approval answers a hold only: it never overrides a `BLOCK`, `SKIP`, `TERMINATE` or `BLACKLIST` from any plugin (egress, and later ingress plugins after a result hold has been answered this turn). An approval not used by its call (for example the tool was blacklisted meanwhile) is dropped, not carried to the next call. Several holds can be pending at once (the results of a parallel batch each ask): each is answered by its own request id. A pause keeps pending holds. An answer given while paused is applied once, when the session resumes; an abort drops them (and answers the calls it drops in the ledger with an error row that says their outcome is unknown). While paused, the stricter of two answers to one hold wins: a block over a skip, a skip over an approval, in either order. An answer for a request id nobody asked about changes nothing and is logged as a warning that names the id.

### No operator

A hold in a run with nobody to answer is refused: with `hitl_mode` unset or `interactive` and a non-interactive session, `mas-ctl` wires a responder that answers BLOCK. Only `hitl_mode: auto_approve` in the spec approves without an operator.

This covers holds from the `hitl_on_tool` and `hitl_on_tool_result` flags too. They are options of a governance plugin (`sample_governance`), so the kernel sees the same hold request as for any other plugin: the decision's policy name is not part of the request, and telling a flag from a plugin would mean matching plugin names. A batch run that used to rely on the implicit approval sets `hitl_mode: auto_approve` (tutorial 1 ships `governance-hitl-auto-approve.yaml` for this).

## See also

- [Tutorial 14: governance and HITL](../tutorials/14-governance-hitl/README.md)
- [Agent manifest](agent.md): where `spec.governance` lives
- [Plugin bindings](plugin-bindings.md): entry syntax
- [Control manifest](control.md): attach governance to an existing agent
