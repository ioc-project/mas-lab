<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Reliability: retries, circuit breaker, error policy

This page covers what happens when an LLM call or a tool call fails: retries, the circuit breaker, `error_policy`, defaults, and logging. Read it when a run stops on an error you expect to recover from.

## The problem

Calls fail for different reasons. A dropped socket is worth a retry. A bad API key is not. The runtime sorts each failure into one of four *failure classes*, then applies one rule per layer.

Example: the infra layer retries a dropped socket. A tool `ValueError` goes back to the model as a tool result.

This is a runtime topic, not a YAML kind. Agent field lists are in [agent.md](../manifests/agent.md). The governance chain and its plugins are in [governance.md](../manifests/governance.md). Infra retry is a pipeline layer ([infra.md](../manifests/infra.md#llm-retry)).

Terms: *infra* is the layer that says where things are and how to reach them (LLM endpoint, tool servers). *Governance* is the policy layer that approves, blocks, or retries calls. A *plugin* is a unit of behaviour that a manifest selects by name. A *flavour* is the glue that links the logic spec to the infra (its `bind`). A *run* is one execution of an agent or MAS.

## Layers

Two layers share one taxonomy: `transient`, `unavailable`, `application`, `fatal`. Infra retry, the circuit breaker, and ingress governance therefore agree on *what happened*. A third layer, the lab, retries whole runs.

| Layer | Where | What it does |
|-------|--------|----------------|
| **Infra** | retry layer around llm and tool calls | Re-issues the same call (`RetryPolicy` and the retry loop live in `library-standard`, `mas.library.standard.lib.retry`, shared by the layer and the eval judge calls). After the budget is spent, an optional **circuit breaker** layer acts on `unavailable`. |
| **Governance** | Ingress, after the call returns (the `_end` hook) | `error_policy` maps the typed failure onto `allow`, `retry`, `block`, or `skip`. Plugin: `retry_on_error`. |
| **Lab** | `mas-lab benchmark run` | Re-issues a failed scenario, item, and run (`retry.params.max_attempts`, default 3). Independent of `n_runs`. |

- Application tool errors stay a `TOOL_RESULT` (working memory).
- Exhausted LLM failures stay `ERROR`.
- Unknown tool names are `application` / `TOOL_UNKNOWN`. They are not circuit-breaker `unavailable`.

Schemas: [`control-binding.schema.yaml`](../schemas/runtime/fragments/control-binding.schema.yaml), [`retry-policy.schema.yaml`](../schemas/runtime/fragments/retry-policy.schema.yaml).

Code:

- Engine helpers: `mas.runtime.reliability` (taxonomy, classify, infra retry).
- LLM HTTP POST: the `llm_provider` plugin (`mas.library.standard.plugins.llm.http`); retry wraps that call, it is not a loop inside the client.
- Circuit breaker layer: `mas.library.standard.plugins.layers.circuit_breaker`; its rules, state and probe all live in that one plugin. Its state lives in the running spec (`spec.layer_state`), changed only through the session's control handle and decided by its spec machine (no lock in the plugin); a tool that declares a `probe` is taken out of the spec while its circuit is open and put back when the probe passes.
- Health probe layer: `mas.library.standard.plugins.layers.health_probe`. The breaker is reactive (it learns a target is down when a call fails); this layer is proactive. Every `interval_s` (default 30), at the next LLM call, it runs the probe each target declares: a tool with `probe: {arguments: {...}}`, or a peer with `probe: true` in `spec.communication.peers` (an A2A link fetches the remote agent card afresh; a link without a probe is skipped). A probe that fails takes the target out of the running spec (`enabled: false`, `disabled_by: health_probe`) and a probe that passes puts back only what this layer took away; a target the breaker or an operator disabled stays as it is. List `health_probe` on the infra pipeline next to `circuit_breaker`.
- Timeout layer (opt-in, no default step): `mas.library.standard.plugins.layers.timeout`. List `{layer: timeout, params: {timeout_s: 20}}` (default 30) on an infra pipeline or a tool pipeline to bound one attempt of a model call, a tool call or a send (`for: [llm, tool, send]`). A late call fails as a transient `TIMEOUT` of its target, so the retry layer above it tries again and the breaker counts it. A call that announced a shorter `deadline_s` keeps it. It sits under retry and the breaker (priority 55).
- Sends (`for: send`): a message to a peer is a call of kind `send` (`mas.runtime.layers.call.send_call_of`, target `peer:<id>`, wire op `TRANSPORT_MSG`). A layer that declares `send` in its kinds wraps it. A send repeats only when its call says `idempotent=True`, since a repeat reaches the peer twice. Retry, the breaker and the health probe do not declare `send` by default: opt in with `for: [..., send]` on the step.
- Fallback of sends (opt-in): a peer with several links (an Application row's `links:`, ranked by `priority`; peers found with `spec.agency.discover_peers`) has one route and its other links as alternates. List `{layer: fallback, for: [send], params: {max_routes: 2, on: [unavailable], deadline_s: 30}}` on the infra pipeline and a send whose link failed goes to the next link: `max_routes` caps the links tried (default 3), `on` lists the failure classes that move it on (default `transient`, `unavailable`), `deadline_s` is one deadline across the links. The params are those of the `fallback` layer (`PARAMS_SCHEMA` in `mas.library.standard.plugins.layers.fallback`); `ctl` hands them to the routes at wiring time. A message that has no fixed `message_id` moves to the next link only if it never left (a refused connection, an open circuit), so a peer never gets it twice. The link that carried the message is stamped in the tool result and in the journal result line (`route`, `route_table`).
- Fallback and the shared breaker (opt-in): a `fallback` step (`per: all`, priority 90) sends a call that failed on one route to the next route of its name (model, tool or send); a `circuit_breaker` step `per: all` (default priority 95, above the fallback; a lower one is refused) counts the call once under its name. A call that may not run twice moves only when its request never left (`sent` false on the typed failure). A retry that gives up raises `RetryExhausted`. The whole pipeline, discovery and how to write a provider: [routing.md](routing.md).
- Model failover (opt-in): `models.router.failover` on the infra, see [Routing models](../manifests/infra.md#routing-models).
- Logger: `mas.runtime.reliability`.

---

## Defaults (bare agent, no overlay)

For ordinary chat and LLM HTTP, the runtime retries a dropped socket, connect-refused, or HTTP 500. It shows a tool `ValueError` to the model. A bad TLS setup stops the turn. A dropped keep-alive socket also drops the pooled HTTP client so the next try opens a new connection. A streamed response is not retried after a chunk has already been shown.

| Knob | Default |
|------|---------|
| LLM `max_attempts` | `4` (documented default pipeline) |
| LLM `retry_on` | `[transient, unavailable]` |
| LLM `backoff_s` / `backoff_multiplier` / `jitter` | `0.5` / `2.0` / `true` |
| LLM `require_idempotent` | `false` (HTTP POST of the same payload is treated as idempotent) |
| LLM `max_backoff_s` | unlimited |
| LLM `honor_retry_after` / `max_retry_after_s` | `true` / `60` |
| Tools `max_attempts` | `2` |
| Tools `retry_on` | `[transient, unavailable]` |
| Tools `require_idempotent` | `true` (transient retries only if the tool is idempotent: Tool YAML `spec.idempotent: true`, or `ToolContract.is_idempotent()`) |
| Circuit breaker | **off** (omit `spec.control.circuit_breaker`, or set `null`) |
| Ingress (no recovery plugin) | `gov_ingress_profile` **PERMISSIVE** (ALLOW engine ERROR) |
| `error_policy.*` | **unset** until `retry_on_error` is installed |
| `error_recovery_plugin` | unset |
| `max_gov_retries` | `2` |
| Lab run `max_attempts` | `3` (`experiment.retry.params.max_attempts`; set `1` to disable) |
| `budget` governance plugin | not named (no call-count ceiling) |

### `with-hardened`

One Control, written once and attached to every agent you deploy: `pkg://mas.library.standard/controls/with-hardened.yaml`.

| Knob | Value |
|------|--------|
| Egress | `gov_no_undeclared_tool`, `gov_no_undeclared_peer` |
| Call ceilings | the `budget` plugin: `max_llm_calls: 50`; `max_tool_calls: 100` |
| Ingress | `retry_on_error` with `error_recovery_plugin: retry_on_error` |
| `error_policy` | transient/unavailable → `retry`; application → `allow`; fatal → `block` |

```bash
mas-ctl chat agent.yaml \
  --control pkg://mas.library.standard/controls/with-hardened.yaml \
  --control pkg://mas.library.standard/controls/observability-native.yaml
```

Two production settings are not governance, so they are not in it. The infra retry already defaults to 4 LLM and 2
tool attempts (documented in `runtime/layers/defaults.yaml`). The circuit breaker is off unless the infra pipeline lists it.
`standard:llm-proxy-hardened` (and `standard:tool-server-hardened`) turn the breaker on for those leaves:
`failure_threshold` 5, `reset_timeout_s` 30, `on: [unavailable]`, with retry outside the breaker. The dispatch-loop
cap is `design_pattern.params.max_steps` (or a RuntimeEngine manifest). `with-hardened` was an overlay that
patched the agent spec; it is now a Control for call ceilings and error policy.

### Testing one setting against another

Every retry or breaker step around an llm, tool, or send call has a name (`retry-llm`, `retry-tool`, `breaker-llm`,
`breaker-tool` in the defaults and the hardened bundles; otherwise `<layer>-<for>`). An overlay, or an experiment
factor, addresses one step by that name and leaves the others alone. `enabled: false` switches a step off without
removing it, and for `retry` it also keeps the documented default from coming back:

```yaml
kind: Overlay
spec:
  target: {kind: Infra}
  patch:
    pipeline:
      - id: breaker-llm
        enabled: false             # arm B: no breaker
      - id: retry-llm
        params: {max_attempts: 1}  # and one attempt
```

`mas-ctl infra resolved` prints each step with its `id` and marks a disabled one, so the arm that ran is on record.

---

## Retry-After and context-length failures

**Retry-After.** A 429 or 5xx response may say how long to wait. The runtime reads, in order: header `retry-after-ms` (milliseconds), header `retry-after` (seconds, or an HTTP-date), then a Google RPC `error.details[]` entry whose `@type` ends in `RetryInfo` with `retryDelay` such as `"3s"`. A malformed value is skipped. A negative value counts as `0`. With `honor_retry_after: true` (the default) the sleep before the next try is `max(backoff, server_delay)`, so the hint can lengthen the wait but never shorten it. A hint longer than `max_retry_after_s` (default 60 seconds) is not waited for: the server wants the caller back much later, so retrying now would only be refused again, and the call fails with the server's delay on the failure (`retry_after_s`). Set `honor_retry_after: false` to keep the plain backoff. The retry log line shows the server delay when it is used.

**Context length.** A 400 or 413 whose API error says the prompt is too long (for example `context_length_exceeded`, "maximum context length", "prompt is too long") is classified as `application` with code `CONTEXT_LENGTH_EXCEEDED`. The call is not retried as is. The engine raises that model's token scale (the provider's count over the estimate when the error states it, and at least 10% more), assembles the request again so the context manager trims or summarizes to the smaller budget, and sends it once more. If that also fails, the call fails with this code. `spec.context_manager.params.compaction.on_provider_overflow: fail` turns the retry off. It does not open the circuit breaker beyond what `application` already does. The operator message says the prompt does not fit the model context window: set `context_window` to the model's real limit so the history is trimmed to fit, or use a model with a larger window.

## Failure classes

| Class | Meaning | Infra default | Ingress default |
|-------|---------|---------------|-----------------|
| `transient` | Peer answered or the socket dropped; a second identical call may work (429, 5xx including 500, timeout, reset). | LLM retries; tools retry only if idempotent | `allow` (`retry` on `with-hardened`) |
| `unavailable` | Peer is not there (connect refused, DNS, missing provider, open circuit). | LLM and tools retry (LLM POST is treated as idempotent) | `allow` (`retry` on `with-hardened`) |
| `application` | Call ran and returned a domain error (4xx body, tool `ValueError`, unknown tool name). | Never retried | `allow` (store in WM) |
| `fatal` | Will not heal without a config change (TLS verify, 401/403). | Never retried | `block` |

To make a provider trip the breaker, declare a tool as down with `ExplicitToolUnavailableError`.

---

## Spec knobs

### `spec.control.retry.llm` / `.tools`

`spec.control` is deprecated: `retry` and `circuit_breaker` still apply (one warning) and become pipeline steps. Prefer a `retry` / `circuit_breaker` layer on the infra pipeline (next to the LLM cache, scheduler and fault injection); [infra.md](../manifests/infra.md#deprecated-spellings) lists every old spelling and its replacement. Its `budget` and `rate_limiter` keys are read by nothing; call ceilings are the `budget` governance plugin.

| Field | Type | LLM default | Tools default |
|-------|------|-------------|----------------|
| `max_attempts` | integer ≥ 1 | `4` | `2` |
| `backoff_s` | number ≥ 0 | `0.5` | `0.5` |
| `backoff_multiplier` | number ≥ 1 | `2.0` | `2.0` |
| `jitter` | boolean | `true` | `true` |
| `retry_on` | list of failure classes | `[transient, unavailable]` | `[transient, unavailable]` |
| `require_idempotent` | boolean | `false` | `true` |
| `max_backoff_s` | number ≥ 0 or omit | unlimited | unlimited |
| `honor_retry_after` | boolean | `true` | `true` |
| `max_retry_after_s` | number ≥ 0 | `60` | `60` |

`spec.control.retry.llm` becomes a pipeline step. Prefer a `retry` layer on the infra pipeline.

### `spec.control.circuit_breaker`

Omit the key (or set `null`) to leave the breaker off. If the key is present, it becomes a `circuit_breaker` pipeline step (default `threshold`). Prefer `standard:llm-proxy-hardened`. It is not a kernel operation and not a governance plugin.

Card: [circuit-breaker.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/layers/circuit-breaker.md).

| Field | Type | Default when present |
|-------|------|----------------------|
| `plugin` | string | `threshold` |
| `enabled` | boolean | `true` |
| `failure_threshold` | integer ≥ 1 | `5` |
| `reset_timeout_s` | number ≥ 0 | `30` |
| `"on"` | list of failure classes | `[unavailable]`. **Quote the key** in YAML: bare `on` is boolean true. |
| `probe` | boolean | `false`. When on, the provider's own health check (`probe()`) runs before the half-open call is sent; an endpoint that does not answer keeps the circuit open for another `reset_timeout_s` and the call is not sent. |

### `spec.governance[].error_policy` + `error_recovery_plugin`

These YAML fields are flattened from any plugin stanza. The runtime installs the named plugin on the ingress chain. The kernel only applies the resulting `GovernanceAction`. Chain semantics are in [governance.md](../manifests/governance.md).

| Field | Values | Default |
|-------|--------|---------|
| `error_policy.transient` | `allow` `retry` `block` `skip` | `allow` |
| `error_policy.unavailable` | same | `allow` |
| `error_policy.application` | same | `allow` |
| `error_policy.fatal` | same | `block` |
| `error_recovery_plugin` | plugin id | unset (ingress follows `gov_ingress_profile`) |

Ingress `retry` re-issues the scheduled LLM or tool call up to
`max_gov_retries` (default 2).

### Environment (last-minute override, read once by the command line)

The stable way is a `retry` layer on the infra pipeline (`max_attempts`, `backoff_s`). These keys are for a one-off change from the command line.

| Variable | Effect |
|----------|--------|
| `MAS_LLM_HTTP_RETRIES` | Extra LLM HTTP retries (`attempts = retries + 1`). Default `3`. |
| `MAS_LLM_HTTP_RETRY_BACKOFF` | Base backoff seconds (minimum `0.05`); also disables jitter. |

ctl reads these for one interactive session and passes the values down. The runtime does not read them. They fill keys the pipeline retry did not set. An explicit pipeline param wins. Do not put them in `.env` profiles. Write the same values in the `retry` layer of the spec instead. See [user-config.md](../user-config.md).

---

## Logging

The logger name is **`mas.runtime.reliability`**. Filter JSON logs on `mas.reliability=true`.

| Outcome (`mas.outcome`) | Level | When |
|-------------------------|-------|------|
| `retry` | WARNING | Infra will sleep and re-issue the same call |
| `recovered` | INFO | Call succeeded after at least one retry |
| `no_retry` | WARNING | Classified failure that the policy will not retry |
| `exhausted` | ERROR | Retry budget spent |
| `circuit_open` / `circuit_half_open` / `circuit_closed` | WARNING / INFO | Breaker state change |
| `llm_error` | ERROR | Engine returns `ERROR` after provider retries |
| `ingress_retry` / `ingress_block` / `ingress_skip` | WARNING / ERROR | Ingress `error_policy` decision |

Each record also carries `mas.target`, `mas.failure_class`, `mas.failure_code`, `mas.attempt`, `mas.max_attempts`, and `mas.delay_s` when they apply.

Native `events.jsonl` `governance_decision` rows for ingress include `failure_class`, `failure_code`, and `retry_attempts` when the engine set them. Infra re-attempts appear in logs only. They happen in the retry layer around the provider call, before `_end`.

---

## Where reliability behaviour goes

A flavour is the glue between the logic spec and the infra (`bind`). It is not a dump of every agent plugin. Behaviour that changes the trajectory belongs on Agent `governance[]` and `control`, usually through stacked overlays. See [governance.md](../manifests/governance.md) and [flavour.md](../manifests/flavour.md).

| Concern | Overlay / plugin | Notes |
|---------|------------------|--------|
| Undeclared tools | `with-hardened` → `gov_no_undeclared_tool` | Egress chain BLOCK |
| Leftover send dest | `with-hardened` → `gov_no_undeclared_peer` | Egress chain BLOCK when dest is not in `delegates_to` |
| Typed retry / breaker | `with-hardened` → `retry_on_error` (Control); infra retry defaults and `standard:llm-proxy-hardened` for the breaker | Infra then ingress |
| Native traces | `observability-native` | Sequence, not chain |
| Checkpoints / resume | separate overlay | Compose it. The flavour does not carry it. |
| Backtrack on application errors | `error_policy.application` or a dedicated plugin | The default is `allow` (stored in working memory). |
| HITL | `sample_governance` stanza on the chain | The flavour should not own HITL (human in the loop) |

---

## Full example

```yaml
spec:
  tools:
    # The Tool YAML sets spec.idempotent: true so transient retries apply.
    - ref: ./tools/get_metrics.tool.yaml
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
  control:
    retry:
      llm:
        max_attempts: 4
        retry_on: [transient, unavailable]
      tools:
        max_attempts: 2
        retry_on: [transient, unavailable]
        require_idempotent: true
    circuit_breaker:
      failure_threshold: 5
      reset_timeout_s: 30
      "on": [unavailable]
```

## See also

- [Governance](../manifests/governance.md)
- [Agent manifest](../manifests/agent.md)
- [Infra](../manifests/infra.md)
- [Tutorial 11: sessions and recovery](../tutorials/11-sessions-and-recovery/README.md)
- [Tutorial 14: governance and HITL](../tutorials/14-governance-hitl/README.md)
