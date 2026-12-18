<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Compiled agent defaults

This page shows what a minimal `Agent` manifest expands to. Read it to see which defaults the runtime applies to the fields you leave out.

## The problem

A minimal manifest omits most fields. `mas-ctl compile` fills each omitted field before the runtime sees the manifest. It sets the plugin for every singleton slot (`design_pattern`, `context_manager`, `assembler`, `communication.receive_api`). It sets the sub-plugin that one slot composes (`context_manager.params.summarizer`). It sets every attribute each plugin takes.

A *plugin* is a unit of behaviour that a manifest selects by name. Three forms give the **same runtime behaviour**: omit the field, write the plugin name, or write the fully expanded object. See [plugin-bindings.md](../manifests/plugin-bindings.md).

This page is a worked example, not a schema. Field-by-field docs are on the pages linked from each block. If a number here looks stale, re-run the command in [Regenerating this page](#regenerating-this-page) and trust its output.

---

## The input: Tutorial 1's minimal manifest

[`docs/tutorials/01-building-an-agent/agent.yaml`](../tutorials/01-building-an-agent/agent.yaml)
declares a model, a description, and a system-prompt fragment. It declares nothing else:

```yaml
apiVersion: mas/v1
kind: Agent

metadata:
  name: qa-agent

spec:
  models:
    - model: gpt-4o

  description: Answer general knowledge questions.
  context:
    intent: "Answer general knowledge questions."
    role: |
      Answer questions clearly and concisely.
```

## The output: `mas-ctl compile agent.yaml`

```yaml
apiVersion: mas/v1
kind: Agent
metadata:
  name: qa-agent
spec:
  models:
  - model: gpt-4o
    context_window: 128000
    temperature: 0.7
    on_truncation: warn
  description: Answer general knowledge questions.
  context:
    intent: Answer general knowledge questions.
    role: 'Answer questions clearly and concisely.

      '
  design_pattern:
    type: react@v1
    params:
      max_cot_pass: 1
      parallel: true
  context_manager:
    type: summarising
    params:
      keep_turns: 10
      hysteresis_ratio: 0.1
      summarizer: llm
      trimmer:
        max_tokens: 128000
        reserve_tokens: 16384
        safety_margin_ratio: 0.1
        on_trim: warn
      compaction:
        in_turn: summarize
        threshold_ratio: 0.8
        keep_rounds: 2
        on_provider_overflow: retry
  assembler:
    type: assembler
    params:
      emit_segments: true
      always_reassemble: false
  communication:
    receive_api:
      type: on-delegation
      params:
        when_busy: queue
```

## What each block is

| Block | Plugin (default) | Attributes | Docs |
|-------|-------------------|------------|------|
| `models[].context_window`, `max_tokens`, `temperature`, `on_truncation` | none, none, `0.7` (the model catalog entry may set another), `warn` | Written for a row that names a concrete model, from the infra `generation` block, then the model catalog. A row you wrote keeps its value. `context_window` is written only when known (an unlisted model warns at run time and uses `128000`); `max_tokens` only when something sets a cap (none is sent otherwise). A `model: any` row is filled once the model is chosen. | [agent.md](../manifests/agent.md#spec-fields) · [context-management](context-management.md) |
| `design_pattern` | `react@v1` (registry alias `react`) | `max_steps` (dispatch-loop cap; unset, no limit, so compile omits it), `max_cot_pass`, `parallel` | [plugin-bindings.md § design_pattern](../manifests/plugin-bindings.md#design_pattern-default-react) |
| `assembler` | `assembler` (`ContextAssemblerPlugin`) | `emit_segments`, `always_reassemble` — builds `messages[]`; **not** where history policy lives | [plugin-bindings.md § assembler](../manifests/plugin-bindings.md#assembler-default-assembler) · [context-assembly.md](../manifests/context-assembly.md#assembler-required-default) |
| `communication.receive_api` | `on-delegation` | `when_busy` (`queue`; `tool` accepts only `queue`) | [Inbox](inbox.md) · [plugin-bindings.md](../manifests/plugin-bindings.md) |
| `context_manager` | `summarising` | `keep_turns`, `hysteresis_ratio`, `summary_threshold`, `archive`, `trimmer.{max_tokens,reserve_tokens,safety_margin_ratio,on_trim}`, `compaction.{in_turn,threshold_ratio,keep_rounds,on_provider_overflow}` | [plugin-bindings.md § context_manager](../manifests/plugin-bindings.md#context_manager-default-summarising) · [context-management](context-management.md) |
| `context_manager.params.summarizer` | `llm` (sub-plugin of `summarising`) | `params.model` omitted → summarizer slot (Agent/MAS/`experiment.models.summarizer`) else agent's primary model. Compile does **not** invent a cheaper summarizer. | [plugin-bindings.md § summarizer](../manifests/plugin-bindings.md#summarizer-sub-plugin-of-summarising) · [summarization.md](../manifests/summarization.md) |

For a model row that names a concrete model, compile writes the limits the run will use: `context_window`, `on_truncation` (default `warn`: what to do when an answer is cut at the output-token limit; `ignore`, `warn`, `error` or `escalate`, see [agent.md](../manifests/agent.md#output-token-limits)) and, only when something sets one, `max_tokens`. Compile reads the infra `generation` block and the model catalog to fill them, and a value the row already has is never changed. A row with `model: any`, and a context window that no source knows, are left unwritten (the 128,000-token fallback is never written).

Every block is a real registered plugin. The runtime resolves `type: react@v1`, `type: summarising`, `type: assembler`, `type: on-delegation`, and `type: llm` through the same registry as an explicit choice. No hidden "if omitted, do X in code" branch exists. The default *is* a binding.

Defaults come from two places:

- The singleton slots (`model`, `design_pattern`, `context_manager`, `assembler`) come from the built-in `runtime/src/mas/runtime/defaults.yaml` of `mas-runtime`.
- `communication.receive_api` is filled from the registered plugin (`on-delegation`, `when_busy: queue`).
- Other slots and sub-plugins (`summarizer`, `tool_provider`, `llm_provider`, `agent_comm`, `hitl_contract`, `user_io_contract`) come from the `defaults:` map in `library-standard/library.yaml`.

You can override the four singleton keys per workspace in `config.yaml` `defaults:`. No agent manifest changes. See [config.yaml, defaults](config.yaml.md#defaults).

## Regenerating this page

The numbers above drift as defaults change. Reproduce them from any manifest. The expansion works on your own agents, not only the tutorial:

```bash
cd docs/tutorials/01-building-an-agent
mas-ctl compile agent.yaml --no-header
```

Add `-o overlays/<file>.yaml` (repeatable) to fold overlays in first. An *overlay* is a small YAML file merged on top of a manifest. See the [compile command reference](../cli/compile.md). To see what a manifest sets versus package defaults, add `--no-defaults` and diff.

## Timeouts, retries and loops: every key, unit, default

MAS Lab imposes no limit on a run by default. A key below that is *unset* means no limit; the few that keep a value
are marked and say why. Every unit is seconds unless the key says otherwise. Production values are written in the
spec or an overlay: see [hardening](hardening.md).

| Key | Where | Unit | Default |
| --- | --- | --- | --- |
| `executor.timeout` | experiment | s per run | unset |
| `mas_ctl.drain_timeout` | `config.yaml` | s | unset |
| `timeout_seconds` | tool spec (advertised to the model, not enforced locally) | s | unset |
| `timeout` | tool server row (MCP `read_timeout_seconds`) | s | unset; the MCP SDK's own transport budget applies (30 connect, 300 read) |
| `proxy.timeout` | LLM infra row | s | unset; the http transport budget applies (30 connect, 300 read between bytes). One rule, `mas.runtime.transport.http_timeout`, shared by the LLM client, the `http` layer and the A2A client |
| `timeout` | `a2a` link / `a2a-harness` | s | unset; the same transport budget (it was 10 s) |
| `timeout` | `stdio-harness` loop | s waiting for a harness reply | unset (it was 60 s) |
| `timeout` | lab controller API and UI requests (chat, run, benchmark, pipeline jobs) | s | unset (they were 60 to 300 s, capped at 1800) |
| `timeout` | `http` row under `bind.agent_comm` | s | unset (no timeout) |
| `timeout_s` | `llm_scheduler` | s waiting for a slot | unset |
| `reply_timeout_s` | `local-group` link | s waiting for a reply | unset |
| `max_steps` | `react`, `state_machine` | dispatch steps per turn | unset |
| `max_spawns`, `max_depth` | `subagents` grant | count | unset |
| `max_scheduled_batches` | pipeline | batches one pipeline run may start | unset (nesting depth is cut at **3**, so processes cannot fork without end) |
| `max_backtracks_per_session` | `governance.backtrack` | count | unset |
| `timeout` | skill script (`run_script`, `sk_shell`) | s | **30, at most 120** |
| `timeout_s`, `reply_timeout_s` | SLIM link | s | **2** (I/O), **120** (reply) |
| `timeout` | identity caller (token exchange) | s | **30** |
| `reset_timeout_s` | `circuit_breaker` layer | s | **30** (only where the layer is declared) |
| `max_gov_retries` | kernel governance binding | re-asks after a governance RETRY | **2** |
| `max_attempts`, `backoff_s` | `retry` layer | attempts incl. the first, s | **4** for LLM, **2** for tools (only where the layer is declared) |
| `max_in_flight` | `llm_scheduler` | concurrent live calls | **8** where the scheduler is declared and the key is omitted (a scheduler exists to limit; `0` is no cap) |
| `limit`, `overflow` | inbox (`receive_api` plugins) | pending messages, `reject` | **64**, `reject`: a bounded buffer, not a run limit; the sender is told |
| `limits.max_sleep_s`, `action_timeout_s`, `max_events_per_run`, `max_http_body_bytes` | lab `environment` | s, s, count, bytes | **60**, **30**, **10 000**, **65 536**: bounds on a simulated environment's fixtures, set under `environment.limits` |
| `health.timeout_s`, `health_timeout` | lab fixtures and services | s to become healthy | **15** / **30**: start-up readiness, not a run limit |
| `max_fires` | `triggers` / `debug_script` | count when `repeat` is set | **10 000** |
| mailbox `limit`, `history_limit`, replay cache | `UserMailbox` 1000, `local-group` history 4096, A2A replay cache 256 entries / 60 s | buffers | bounded memory, not run limits |
| `rounds` | `adversarial_debate` | rounds | **3** (the pattern is its rounds) |
| `max_rounds` | `moderated_rounds` | rounds | **6** (the pattern is its rounds) |

The bold rows are kept on purpose. A skill script runs code a skill author wrote, so the sandbox keeps a ceiling (one
pair of constants, `DEFAULT_TIMEOUT_S` and `MAX_TIMEOUT_S` in `sandbox/runner.py`, used by every caller). A SLIM session
needs a finite wait and the identity exchange must not hang every call. The retry, circuit-breaker and round values only
act where the spec declares that layer or pattern; each can be set in the spec. The bounded buffers and the environment limits protect memory and the host from a fixture or a peer, not the token budget of a run.

## See also

- [plugin-bindings.md](../manifests/plugin-bindings.md): the binding shape these defaults fill (string equals object, list slots).
- [agent.md](../manifests/agent.md): every `spec` field, not only the plugin slots shown here.
- [context-assembly.md](../manifests/context-assembly.md): how `assembler`, `context_manager`, and `summarizer` cooperate at assemble time.
- [summarization.md](../manifests/summarization.md): thresholds, summarizer and judge model, logs.
- [working-memory-compaction.md](../design/working-memory-compaction.md): why `context_manager` is the single history-policy surface.
- [config.yaml reference](config.yaml.md): the `defaults:` override.
- [Tutorial 1: building an agent](../tutorials/01-building-an-agent/README.md): the manifest this page compiles.
