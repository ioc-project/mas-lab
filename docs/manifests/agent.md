<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Agent manifest (`kind: Agent`)

**Package:** `runtime/` · **Schema:** `agent.schema.yaml` · **apiVersion:** `mas/v1`

An **agent** manifest (`agent.yaml`) declares one LLM actor. It sets the agent's models, context, tools, skills, design pattern, and leftover governance and **observability** (trace output) settings that still apply when no matching [Control](control.md) names them.
Write one for every agent you run alone or place in a **MAS** (multi-agent system).
A MAS manifest references agents by name. **Overlays** (YAML patches) change an agent without copying its file.

Minimal working agent:

```yaml
apiVersion: mas/v1
kind: Agent
metadata:
  name: broker
spec:
  description: "Broker agent. Routes requests to specialists."
```

Terms: [glossary.md](../glossary.md). Hub: [README.md](README.md).

## Contents

- [Top-level fields](#top-level-fields), [`metadata` fields](#metadata-fields), [`spec` fields](#spec-fields)
- Context: [Assembler](#assembler), [ContextSourcesBinding](#contextsourcesbinding), [ContextChunk](#contextchunk), [ContextManager](#contextmanager), [ContextManagerParams](#contextmanagerparams)
- Models: [ModelEntry](#modelentry), [Output-token limits](#output-token-limits), [LlmBinding](#llmbinding)
- Behaviour: [DesignPattern](#designpattern), [Behavior](#behavior), [Delegation](#delegation), [Tool](#tool)
- Memory: [MemorySeedEntry](#memoryseedentry), [MemoryConfig](#memoryconfig), [WorkingMemory](#workingmemory)
- Control: [GovernanceBinding](#governancebinding), [Budget](#budget), [ControlBinding](#controlbinding), [ObservabilityBinding](#observabilitybinding)
- [Schema source](#schema-source)

---

## Top-level fields

Every manifest starts with four required top-level fields.

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `apiVersion` | `string` | yes | Must be `mas/v1`. |
| `kind` | `string` | yes | Must be `Agent`. |
| `metadata` | object | yes | Identity and tagging. See [`metadata` fields](#metadata-fields). |
| `spec` | object | yes | Runtime behaviour. See [`spec` fields](#spec-fields). |

Extension properties (`x-*`) are allowed at the top level. The runtime ignores them. They carry UI metadata and canvas state.

---

## `metadata` fields

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `name` | `string` | yes | — | Agent ID. Must match the workflow node id that references this agent. Must not contain `/` or `\`, because a file path is not a name. |
| `description` | `string` | no | `""` | Human-readable description of this agent. |
| `version` | `string` | no | `"0.1.0"` | Semver string (`major.minor.patch`). |
| `tags` | `string[]` | no | `[]` | Free-form tags for filtering and grouping. |

Extension properties (`x-*`) are allowed and ignored by the runtime.

---

## `spec` fields

`spec.description` is the only required field. A plugin is a class that a library registers and a manifest names ([plugin-bindings.md](plugin-bindings.md)).

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `description` | `string` | **yes** | — | One-line summary for delegation tools, the AgentCard, and registry discovery. Write it from the delegator's perspective. The runtime does **not** inject it into the LLM system prompt. Use `context.*` for prompt text. |
| `context` | `object` | no | — | Named chunks injected into the system prompt. You choose the keys (`role`, `intent`, ...). See [`ContextChunk`](#contextchunk). |
| `params` | `object` | no | `{}` | Free-form string key/value params forwarded to infra middleware. The kernel does not consume them. |
| `models` | `ModelEntry[]` | no | `[]` | Preferred models for this agent. See [`ModelEntry`](#modelentry). |
| `communication` | object | no | — | What the agent says to and hears from others. `send_api` and `receive_api` pick the plugins for the two halves ([Send API](#send-api), [Receive API](#receive-api)). Next hops: `peers` is a list of ids or `{id, enabled, delegate}` (`delegate: false` keeps a peer reachable with no `delegate_to_<id>` tool). mas-ctl writes it from the MAS workflow, or you write it for an agent run alone; the Flavour binds each peer to infra. See [Delegation](#delegation). |
| `design_pattern` | object \| null | no | `react` | Reasoning strategy. See [`DesignPattern`](#designpattern). |
| `context_manager` | object | no | `summarising` | Keeps history inside the context window (the model's maximum input size). See [`ContextManager`](#contextmanager). |
| `assembler` | string \| object \| null | no | `assembler` | Builds the LLM `messages[]` from context. |
| `memory_seed` | `MemorySeedEntry[]` | no | — | Documents to index into memory at startup. See [`MemorySeedEntry`](#memoryseedentry). |
| `memory` | string \| string[] \| object | no | — | Memory backend configuration. Not used yet: the schema accepts it, the runtime ignores it. See [`MemoryConfig`](#memoryconfig). |
| `working_memory` | object | no | — | Cross-turn history persistence for delegated agents. See [`WorkingMemory`](#workingmemory). |
| `checkpoint` | object | no | `{mode: none}` | Session checkpoint (saved session state) cadence, retention, portability, and automatic resume. See [checkpoint.md](checkpoint.md). |
| `skills` | `string[]` | no | `[]` | Skills to activate. A skill is a packaged instruction bundle the agent loads on demand. Use a bare name or `@library/name`. Resolution order: app-local, libraries, packages. See [system-plugins.md](system-plugins.md#implicit-enablement). |
| `tools_ref` | `string` \| null | no | `null` | Logical tool-set name for an infra `ToolRegistry`: a lowercase id such as `web-tools`, with no paths or extensions. Not used yet: the schema validates it, and this release loads no tools from it. |
| `tools` | `Tool[]` | no | `[]` | Per-agent application tool declarations (a tool is a function the LLM can call), in three forms. See [`Tool`](#tool). Syscalls are `spec.system_plugins`; a `{kind: system, name}` entry is its deprecated spelling. |
| `system_plugins` | list | no | `[]` | System plugins this agent is granted. A name, or `{name: settings}`. See [system-plugins.md](system-plugins.md). |
| `behavior` | object | no | — | Runtime capability flags. See [`Behavior`](#behavior). |
| `governance` | `GovernanceBinding` | no | `[]` | Deprecated leftover. Still applied when no matching Control names governance. Live home is a Control set. See [governance.md](governance.md). |
| `hitl_contract` | string \| object | no | `registry` | Human-in-the-loop (HITL) approval plugin. A plugin binding: a name or `{type, ref, params}`. An instance from the embedding host overrides it, which keeps interactive CLI adapters working. Shipped: `registry`, `auto_resolve`. |
| `user_io_contract` | string \| object | no | `registry` | Plugin that sends progress updates to the user. The host overrides it the same way as `hitl_contract`. |
| `loop` | string \| object | no | the kernel main loop | Who runs this agent's tasks: an `agent_loop` plugin binding, a name or `{type, params}`. Named, a task goes to that loop instead of the kernel loop, for example `a2a-harness` (a remote A2A agent) or `stdio-harness` (a command on stdin and stdout). MAS Lab keeps the boundary (transports, identity, Controls, observability); what the harness does inside is its own. See [Agent loop](../references/agent-loop.md). |
| `llm` | `LlmBinding` | no | `{}` | **Deprecated** engine overrides (model, temperature, ...). Prefer `spec.models[]`. See [`LlmBinding`](#llmbinding). |
| `budget` | object | no | `{}` | **Deprecated.** Call-count ceilings the engine still enforces; use the `budget` governance plugin in a Control. See [`Budget`](#budget). |
| `control` | `ControlBinding` | no | `{}` | **Deprecated.** `retry` and `circuit_breaker` still apply and move to the infra pipeline; `budget` and `rate_limiter` are read by nothing. See [`ControlBinding`](#controlbinding). |
| `observability` | `ObservabilityBinding` | no | `null` | Deprecated leftover. Still applied when no matching Control names observability. Live home is a Control set. See [`ObservabilityBinding`](#observabilitybinding). |
| `context_sources` | `ContextSourcesBinding` | no | `null` | Context source plugins, including the skill engine. See [`ContextSourcesBinding`](#contextsourcesbinding). |

#### Not used yet

- `memory`: the schema accepts it, the runtime ignores it.
- `tools_ref`: the schema validates it, and this release loads no tools from it.

---

## Sub-schemas

### Assembler

_Used by:_ `spec.assembler`

The assembler builds the LLM `messages[]` from context. The schema accepts a plugin-name string, `null`, or an object with `type` or `ref`. The only shipped assembler is `assembler` (aliases `context-assembler`, `ctx-assembler`). Its `params`:

| Param | Default | Description |
|-------|---------|-------------|
| `token_budget` | unset | Maximum estimated tokens for injected context parts; unset means no part eviction. |
| `always_reassemble` | `false` | Re-inject context parts on every LLM call. By default they are injected once per turn. History management runs on every call either way. |
| `emit_segments` | `true` | Emit `context_assembled` and per-part provenance events, so traces show which context parts each call received. |

History policy is not an assembler param. It lives on `spec.context_manager`. See [plugin-bindings.md](plugin-bindings.md#assembler-default-assembler).

```yaml
assembler:
  type: assembler
  params: {token_budget: 6000}
```

### ContextSourcesBinding

_Used by:_ `spec.context_sources`

An ordered list of context-source plugin ids. Today they select the skill engine (`native`, `adk`, or `langchain`, from `library-skills`) that loads the skills listed in `spec.skills`. An entry is a bare id or a single-key object with these options:

| Option | Default | Description |
|--------|---------|-------------|
| `base_dir` | — | Directory to load skills from. |
| `auto_inject` | `false` | Grant `run_skill_script` even if no listed skill ships `scripts/`. |
| `pin_activated` | `true` | Keep activated skill bodies pinned in the system prompt. |
| `allow_unload` | `false` | Advertise `activate_skill(name, unload=true)`. Off by default because the Agent Skills spec has no unload. |
| `auto_load` | `false` | Activate every listed skill at session start instead of waiting for `activate_skill`. |

```yaml
context_sources:
  - native:
      auto_load: true
```

### ContextChunk

_Used by:_ `spec.context.<key>`

Each value under `spec.context` is a named chunk. The runtime injects it into the system prompt under `[key]`. Three forms exist:

| Form | Type | Description |
|------|------|-------------|
| Inline string | `string` | Injected as literal text, unless the value resolves to an existing file under the agent manifest directory (such as `prompts/role.md` or `./prompts/role.md`). |
| File reference | `{ ref: string }` | Always loads the file at `ref`, relative to the agent manifest directory. A missing path raises `ContextRefNotFoundError` at bootstrap. |
| Fragment list | list of strings and/or `{ ref }` | Fragments are resolved and joined with newlines. An overlay can add or remove one fragment with `$op` ([overlay.md](overlay.md#merge-semantics)). |

**Example:**

```yaml
context:
  role: |
    You are a telemetry analyst…
  intent:
    ref: "./prompts/intent.md"
```

---

### ModelEntry

_Used by:_ `spec.models[]`

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `model` | `string` | **yes** | — | LiteLLM-style model string, such as `vertex_ai/gemini-3-pro-preview`. Use `any` to inherit the MAS, experiment, infra, or workspace default model. See [mas.md](mas.md#modelentry). |
| `hint` | `string` | no | — | A label that picks a model when `model` is `any`: the first infra `models.served` row whose `hints` hold it, or whose real model name contains it. Ignored when `model` names a model. See [Served models](infra.md#served-models). |
| `id` | `string` | no | `"main"` | Logical model ID within this agent. Use `main` for the primary model. |
| `kind` | `string` | no | — | Wire-protocol plugin for model calls (`openai`, `anthropic`, `gemini`, `azure`, `bedrock`, `vertex`, `openresponses`, `groq`, …). |
| `temperature` | `number` [0.0–2.0] | no | `0.7` | Sampling temperature. |
| `max_tokens` | `integer` ≥ 1 | no | unset | Output-token budget; omitted means no limit is sent. |
| `max_completion_tokens` | `integer` ≥ 1 | no | unset | Explicit cap on answer plus reasoning. The request never carries both token-limit fields. |
| `on_truncation` | string or object | no | `warn` | Action when the provider returns `finish_reason: length`. See [Output-token limits](#output-token-limits). |
| `context_window` | `integer` ≥ 1 | no | `128000` | Input context-window size for model-aware assembly. Compile fills it from the model catalog. An unknown model uses `128000`. |
| `reasoning` | object | no | — | Thinking controls: `effort`, `budget_tokens`, `exclude`, `mode`, `think`, `include`. See [llm-reasoning.md](llm-reasoning.md). `reasoning_effort` is a deprecated alias for `reasoning.effort`. |
| `extra` | object | no | — | Protocol-specific fields forwarded on the request body. |
| `tool_call_recovery` | `true` or list | no | off | Read tool calls a model wrote as text. See [Textual tool calls](#textual-tool-calls). |

A row also accepts these static Chat Completions sampling fields: `top_p`, `top_k`, `min_p`, `min_tokens`, `presence_penalty`, `frequency_penalty`, `repetition_penalty`, `seed`, `n`, `stop`, `logit_bias`, `logprobs`, `top_logprobs`, `parallel_tool_calls`, `response_format`, `verbosity`, `service_tier`, `store`, `metadata`, `modalities`, `prediction`, `prompt_cache_key`, `prompt_cache_retention`, `prompt_cache_breakpoints`, and `user`. The schema is [`llm-sampling.schema.yaml`](../schemas/runtime/fragments/llm-sampling.schema.yaml).
The [model catalog](llm-model-catalog.md) records which fields each model honours. The three `prompt_cache_*` fields are explained in [llm-prompt-cache.md](llm-prompt-cache.md); how each protocol maps these fields is in [llm-providers.md](llm-providers.md).

Do **not** put `api_base` or `api_key` here. They belong in the flavour or infra manifest (`api_key` is a SecretRef).

**Example:**

```yaml
models:
  - model: vertex_ai/gemini-3-pro-preview
    temperature: 0.3
    max_tokens: 4096
```

#### Output-token limits

By default, requests send neither `max_tokens` nor `max_completion_tokens`. The provider's server default applies.
The runtime lowers a configured budget per call so that the estimated prompt plus completion fits `context_window`. The effective cap is also bounded by the lower of infra `spec.models.generation.max_output_tokens` and the model catalog's `max_output_tokens`.

| Setting | Meaning |
|---------|---------|
| `max_tokens` | Output budget; reasoning models may map it to `max_completion_tokens`. |
| `max_completion_tokens` | Explicit answer plus reasoning budget. Takes precedence over `max_tokens`. |
| `on_truncation` | `ignore`, `warn` (default), `error`, or `escalate`. Object form accepts `factor` (default 2), `max_tokens`, and `retries` (default 1). Retries count against `spec.budget.max_llm_calls`. A reply cut at the limit in the middle of a tool call is never run: `warn`, `error` and `escalate` (after its retries) fail the model call, and none of the tool calls of that reply runs. `ignore` keeps the cut call. A cut reply with no tool call: `warn` logs, `error` fails, `escalate` retries then logs, `ignore` is silent. |

The object form of `on_truncation`:

<!-- schema-fields: runtime/fragments/llm-truncation.schema.yaml#/oneOf/1 -->
| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `action` | `ignore` \| `warn` \| `error` \| `escalate` | no | `"warn"` | ignore — return the truncated text silently. warn — return it and log a warning. error — fail the LLM call (engine ERROR). escalate — retry the same request with a larger budget, then warn if still truncated. |
| `factor` | `number` | no | `2` | escalate: next budget = current budget × factor. When no limit was sent, the current budget is the completion_tokens the server reported. |
| `max_tokens` | `integer` | no |  | escalate: upper bound for retried budgets. Defaults to the output ceiling (infra generation.max_output_tokens, catalog max_output_tokens); with neither, only factor bounds growth. |
| `retries` | `integer` | no | `1` | escalate: maximum retries per LLM call. Each retry counts against spec.budget.max_llm_calls and its tokens are added to the call usage. |
<!-- /schema-fields -->

### Textual tool calls

Some local models write a tool call as text (`get_metrics(service=api)`) instead of a structured call. MAS Lab reads such text only when the model row asks for it:

```yaml
models:
  - id: main
    model: gemma-4
    tool_call_recovery: [call_markup, bare_calls]   # or true for all
```

| Name | Reads |
| --- | --- |
| `call_markup` | `<|tool_call>call:name(args)<tool_call|>` blocks. |
| `bare_calls` | Lines that are only `name(args)` of a known tool. |
| `multiline_bare_calls` | `name(...)` of a known tool spread over several lines. |
| `xml_named_calls` | `<tool_name>body</tool_name>` of a known tool. |
| `json_object_calls` | A whole reply that is a JSON object (or list) naming a known tool. |
| `merged_arg_keys` | Structured arguments with a glued key such as `{"args=[...],script": ...}`. |

A reply with any other text stays an answer: a final answer that quotes `get_metrics(service=api)` on its own line is kept as text. `call_markup` is the exception, as the markup is a call by construction; text around it is dropped, as for a structured call.

The CLI alias `--max-tokens N` expands to `.agent.spec.models[*].max_tokens=N`. For example, `mas-ctl chat agent.yaml --max-tokens 4096` equals `--override '.agent.spec.models[*].max_tokens=4096'`. Explicit `--override` arguments apply afterward.
The environment variables `MAS_LLM_MAX_TOKENS`, `MAS_LLM_MAX_COMPLETION_TOKENS`, and `MAS_LLM_ON_TRUNCATION` fill in settings that the model row does not declare.

LLM traces put `model`, `messages`, offered tools, and `max_tokens` on `llm_call_start`. `llm_call_end` carries `finish_reason`, completion token usage, `truncation_retries`, `tool_calls` when the model asked for tools, and `max_tokens` when the final attempt sent a different cap than the one on `llm_call_start`. See also [infra.md, LLM output-token policy](infra.md#llm-output-token-policy) and [CLI overrides](../cli/overrides.md).

---

### DesignPattern

_Used by:_ `spec.design_pattern`

Selects the agent's reasoning strategy. It defaults to `react` when absent. The value is a plugin-name string (`design_pattern: cot`), `null` (the default), or an object:

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `type` | `string` | mutually exclusive with `ref` | Registered plugin name. Shipped: `react`, `cot`, `single_pass`, `introspection`, `plan_execute`, `tree_of_thoughts`, `deterministic_single`, `deterministic_linear`, `deterministic_parallel`, `deterministic_voting`, `deterministic_staged_debate`, `deterministic_adversarial_debate`, `deterministic_orchestrated_rounds`, `deterministic_supervised`, `deterministic_verifier` ([below](#deterministic-patterns)), `state_machine` ([below](#state_machine)), `moderated_rounds` ([below](#moderated_rounds)), plus aliases (`analyst`, `planner`, `linear`, `reflection`, `tot`, `plan-execute`). |
| `ref` | `string` | mutually exclusive with `type` | Same lookup as `type` (name, alias, or plugin URN such as `mas.dp.react`). File paths and `module://` / `oci://` locators are not resolved in this release. |
| `params` | `object` | no | Plugin parameters. Common keys: `max_steps` (dispatch-loop cap, default none), `max_cot_pass` (default `1`), `parallel` (parallel tool calls, default `true`). See [plugin-bindings.md](plugin-bindings.md#design_pattern-default-react). |
| `config` | `object` | no | Alias for `params` (overlay compatibility); `params` wins when both are set. |

To use your own pattern, register the class as `type: design_pattern` in a library manifest ([Libraries](../libraries.md)) and name it here.

**Example:**

```yaml
design_pattern:
  type: react

# or a pattern registered by your own library:
design_pattern:
  type: my_cot
  params:
    max_steps: 10
```

#### Deterministic patterns

`deterministic_single`, `deterministic_linear`, `deterministic_parallel`, `deterministic_voting`,
`deterministic_staged_debate`, `deterministic_adversarial_debate`, `deterministic_orchestrated_rounds`,
`deterministic_supervised` and `deterministic_verifier`
run no model: they delegate to the agent's peers (`spec.communication.peers`, in that order, without the peers the
spec or the running spec marks `enabled: false`) and build the answer from the replies. The number of agents is
whoever that list names: the pattern does not take a count.

- A reply is read by the agent that sent it, never by its position, with the outcome the kernel recorded: an
  answer, a failure (the call ran and failed) or a refusal (governance or a human did not let it run). Several
  replies are returned as `=== <agent> ===` blocks; a failure or refusal says so in its heading
  (`=== billing (failure) ===`). Only answers vote.
- A vote compares answers case-folded, with whitespace collapsed; a tie goes to the answer seen first.
- The turn state is kept in the kernel's state, so a checkpoint restores a turn in progress.
- An unknown param, or a placeholder a prompt param does not have, ends the turn with `PLUGIN_ERROR`. Write a
  literal brace as `{{` or `}}`.

| Pattern | Params |
| --- | --- |
| `deterministic_linear` | `handoff`: the message to each peer after the first (`{task}`, `{previous}`: the previous peer, `{answer}`: its answer). A peer that fails or is refused ends the chain. |
| `deterministic_staged_debate` | Du et al. 2023 simultaneous debate (`gsm/gen_gsm.py`). `rounds` (default `2`: one independent call, then one debate); `first_prompt` (`{task}`, `{rounds}`); `debate_prompt` (`{round}`, `{rounds}`, `{task}`, `{peers}`: the other peers' **full** previous replies; `{own}`: this peer's full previous reply); `peer_block` (one other peer's reply: `{agent}`, `{reply}`, `{prev}`: the round it came from); `peer_join` (between blocks, default empty); `no_peers` (the `{peers}` text when no other peer answered, default empty); `answer` (a regular expression with one group, e.g. `FINAL ANSWER:\s*(.+)`: used **only for the vote** after the last round; debate prompts still carry the whole replies); `answer_format` (a sentence appended to every prompt, default empty). |
| `deterministic_adversarial_debate` | Liang et al. 2023 MAD (two or more debaters and a moderator). `debaters` (list of agent names, at least two; the first is the affirmative side, the others the negative side) and `judge` (agent name); without them the judge is the last peer and the debaters are the others; `{neg_answer}` is the replies of all the negative debaters; `rounds` (default `3`, at most `10`); prompts `base_prompt` (`{task}`), `player_meta_prompt` and `moderator_meta_prompt` (`{task}`), `affirmative_prompt` (`{task}`, `{base_answer}`), `negative_prompt` (`{task}`, `{aff_answer}`), `debate_prompt` (`{task}`, `{oppo_answer}`), `moderator_prompt` (`{task}`, `{round}`: `first`, `second`, ...; `{aff_answer}`, `{neg_answer}`), `judge_prompt_last1` (`{task}`, `{aff_answer}`, `{neg_answer}`), `judge_prompt_last2` (`{task}`). |
| `deterministic_orchestrated_rounds` | The Centralized architecture of Kim et al. 2025 (agent-scaling). `lead` (the peer that plans, coordinates and synthesises; default: the first peer; every other peer is a worker, and there must be one); `max_rounds` (default `5`); prompts `lead_prompt` (`{task}`, put before every lead call), `plan_prompt` (`{num_agents}`, `{task}`), `plan_retry_prompt` (`{error}`, `{output}`), `coordination_prompt` (`{task}`, `{round}`, `{agent_id}`, `{objective}`, `{focus}`, `{progress}`, `{team}`), `stop_prompt` (`{task}`, `{round}`, `{total_findings}`, `{total_agents}`, `{summary}`, `{findings}`), `synthesis_prompt` (`{task}`, `{findings}`), `worker_prompt` (`{task}`, `{objective}`, `{guidance}`). |
| `deterministic_supervised` | `supervisor` (the peer that reviews, every other peer is a worker; default: the last peer); `review_prompt` (`{count}`, `{task}`, `{outputs}`). |
| `deterministic_verifier` | `verifier` (default: the second peer); `proposer` (default: the first peer, or the one other peer when `verifier` is named); `verify_prompt` (`{task}`, `{proposer}`, `{proposal}`); `result` (`{proposer}`, `{proposal}`, `{verifier}`, `{verdict}`; the default returns the proposal and the verdict). |

```yaml
design_pattern:
  type: deterministic_verifier
  params: {verifier: schedule_agent}
```

`deterministic_staged_debate` follows Du et al., *Improving Factuality and Reasoning in Language Models through Multiagent Debate* (arXiv:2305.14325), and their `gsm/gen_gsm.py` ([reference code](https://github.com/composable-models/llm_multiagent_debate)). Every peer of the entry agent answers; in each later round every peer gets one message with the **full** previous-round replies of the other peers (anonymous fences, simultaneous: a reply of this round is never shown in this round); after the last round the answers are voted on (ties: first seen). The number of agents is never a param: it is `spec.communication.peers`. A peer keeps its conversation across rounds in its working memory; a peer with `working_memory.persistent: false` needs `{own}` in `debate_prompt`. Deviations from the reference:

- Round 1 sends the task as given, not the reference's "Can you solve ..." wording.
- The default prompts say "question" rather than "math problem" and leave the `\boxed{}` sentence to `answer_format`.
- A tie goes to the answer seen first.
- The vote compares answers case-folded with whitespace collapsed; a peer that failed does not vote.
- A single peer gets an empty `{peers}` (`no_peers`).
- The paper's summarisation for five or more agents is not implemented.

Liang et al., *Encouraging Divergent Thinking in Large Language Models through Multi-Agent Debate* (arXiv:2305.19118, [code](https://github.com/Skytliang/Multi-Agents-Debate)), is `deterministic_adversarial_debate`, not a rename of the Du plugin. The debaters are named by `debaters` (at least two, the first is the affirmative side) and the moderator by `judge`; without them the judge is the last peer and the debaters are the others. Flow: the affirmative answers the task (the base answer); each round the debaters speak in turn, then the moderator (the judge) answers a JSON verdict. Each debater after the first answers the one before it, and from round 2 on the affirmative answers the last debater. The reference has two debaters (the flow is then exactly its own); with more, every debater but the first takes the negative side, and the moderator sees all their replies. A non-empty `answer` field ends the debate (as in the reference, the `answer` field is tested, not the preference flag). After `rounds` rounds without one, the judge is asked for the candidates (`judge_prompt_last1`) and then for the final JSON (`judge_prompt_last2`). Deviations: the prompts are task-neutral and the JSON field is `answer`; each role keeps its own chat across calls through its working memory, and its meta prompt is prefixed to its first debate message; the base answer comes from the affirmative peer, not a separate baseline agent, and the judge keeps its history; a moderator reply that is not valid JSON counts as no preference (the reference crashes); a peer whose call fails or is refused ends the turn with that failure; at most 10 rounds.

`deterministic_orchestrated_rounds` is the Centralized architecture of agent-scaling (below). The lead peer is asked for a plan of JSON subtasks (up to three attempts, the error fed back), then each round it writes one guidance message per worker and the workers run as one parallel batch. Stop rules: round 1 always continues; in rounds 2 and 3 the round continues when no finding is longer than 20 characters; otherwise the lead answers `STOP` or `CONTINUE`; the rounds end after `max_rounds`. One synthesis call to the lead over all findings is the answer. `max_rounds` defaults to 5, the paper's value; the configuration shipped with agent-scaling sets 10. Deviations: `STOP` must be the first word of the lead's reply (the reference matches the substring anywhere); the stop prompt names the task; the coordination prompt carries the real round number; there is no `min_iterations`; a guidance reply of 10 characters or less gives "Continue working on: <objective>"; the stop question is not asked after the last round; a lead that does not answer the stop question means `CONTINUE`, and one that does not answer the synthesis gives the findings as the answer; tool-use benchmark parts (environment success, auto submit, the worker tool loop, per-worker environments, the wall-clock limit and the round timeout) are dropped.

##### agent-scaling architectures in MAS Lab

Kim et al., *Towards a Science of Scaling Agent Systems* (arXiv:2512.08296, [agent-scaling](https://github.com/ybkim95/agent-scaling)) names four MAS architectures. They are the same plugins plus the MAS spec, not a second toolkit:

| Architecture | In MAS Lab |
| --- | --- |
| Independent | `deterministic_parallel`: every peer answers the task; the replies are concatenated as `=== <id> ===` blocks, with no vote. |
| Decentralized | `deterministic_staged_debate` with the preset below. |
| Centralized | `deterministic_orchestrated_rounds`. |
| Hybrid | Centralized plus worker-to-worker links: `spec.communication.peers` of the workers. |

The Decentralized preset is a parameter set, not a separate plugin. Name the peers `agent_1` to `agent_3` to match the labels:

```yaml
design_pattern:
  type: deterministic_staged_debate
  params:
    rounds: 10
    first_prompt: "Round 1: produce your best candidate answer to the task independently. Use the available tools and submit your final answer when ready.\n\nTask: {task}"
    debate_prompt: "Debate round {round} of {rounds}.\n\nBelow are your peers' answers from the previous round. Read them carefully. Identify points where you agree, points where they erred, and points where you missed something. Then produce your updated final answer for this round. You may defend your previous answer, refine it, or replace it.\n\n{peers}\n\nProduce your updated final answer now."
    peer_block: "--- Peer response from {agent} (round {prev}) ---\n{reply}"
    peer_join: "\n\n"
    no_peers: "(no peer responses available from the previous round)"
```

Deviations from agent-scaling: the task is appended to the first prompt; votes compare normalised text; a peer that fails in the last round does not vote.

Hybrid is not a pattern or a flag. It is the Centralized pattern with links between the workers, written in the agents' own `spec.communication.peers`; dropping the workers' `peers` gives Centralized:

```yaml
# entry agent
spec:
  design_pattern:
    type: deterministic_orchestrated_rounds
    params: {lead: lead, max_rounds: 5}
  communication:
    peers: [lead, w1, w2, w3]
---
# lead
spec:
  communication:
    peers: []
---
# w1 (w2 lists [w1, w3], w3 lists [w1, w2])
spec:
  communication:
    peers: [w2, w3]
```

In agent-scaling's code the Hybrid is one extra worker round after the lead's synthesis, which cannot change the final answer; the peer links reproduce the paper's Hybrid, not that code path.

#### state_machine

A design pattern written as data: a table of named states. Each state runs one
child and ends with an outcome; the first matching transition picks the next
state. The entry agent's code decides the order, so a negotiation, a router or
a plan-then-check flow is a table, not a plugin. Nothing in the engine knows an
agent name or a protocol.

```yaml
design_pattern:
  type: state_machine
  params:
    start: classify
    max_steps: 20                       # state entries per turn (default: no limit)
    vars: {style: terse}                # initial variables
    states:
      classify:
        run: delegate
        agents: [classifier]
        input: "Which team should handle this?\nCustomer: {task}"
        read: {json: {fields: {team: {enum: [billing, outage]}}}}
        retry: 1
        on:
          - {when: {out.ok: false}, goto: failed}
          - {when: {out.team: billing}, goto: billing}
          - {when: {out.team: outage}, goto: outage}
      billing:
        run: delegate
        agents: [billing]
        input: "{task}"
        on: [{goto: summarise}]
      outage:
        run: delegate
        agents: [outage]
        input: "{task}"
        on: [{goto: summarise}]
      summarise:                        # the entry agent's own ReAct loop
        run: react
        instructions: "Be {style}."
        input: "Write the answer for the customer from: {last.text}"
        on: [{goto: done}]
      failed: {run: end, result: "Could not route the request."}
      done: {run: end, result: "{last.text}"}
```

**Children (`run`).**

| `run` | What it does | Fields |
| --- | --- | --- |
| `delegate` | Sends `input` to each agent of `agents`, one at a time, and reads each reply. The agent can run any design pattern, ReAct included. | `agents`, `input`, `read`, `instruct`, `retry`, `error_detail`, `log`, `log_from`, `log_body`, `log_reply` |
| `pattern` | Any registered design pattern as the child: `plan_execute`, `react`, `cot`, `deterministic_linear`, `moderated_rounds`, another `state_machine`. It runs inside the state with `input` as its task and `agents` (default: all the entry can delegate to) as the agents it may call. Its final answer is the outcome; `read` parses it like a delegate reply (no `retry`). `instructions` and `input` are added to the system prompt while it runs, followed by the child's own prompt lines. | `pattern`, `params`, `with`, `input`, `instructions`, `agents`, `read` |
| `react` | Short for `run: pattern` with `pattern: react`. | `input`, `instructions` |
| `parallel` | Regions that advance together, then join. See below. | `regions`, `join` |
| `tool` | Calls one tool. | `tool`, `args` |
| `end` | Ends the turn; `result` is the reply (a mapping is returned as JSON). With `fail: true` the run ends as failed: as a child or a region its outcome has `ok: false` and `detail` is the result. | `result`, `fail` |

Every other state has `on`: a list of transitions, tried in order.

**Outcome (`out`).** What a state produced, visible in its own `on`:
`ok` (false when the call failed, the reply could not be read after `retry`
attempts, or the model call errored), `text` (the last reply), `detail` (why it
failed), `replies` (one row per agent, with its `agent` and `text` and what
`read` extracted), and the fields of the last reply that `read` extracted.
In the next state the same outcome is `last`.

**Reading replies (`read`).** The only channel back from an agent is its reply
text, so `read` says how to read it, and the state tells the agent how to
answer.
- `read: {json: {fields: {name: rule}}}` takes the first JSON object in the
  reply (bare, or in a code fence) and checks it with a pydantic model built
  from the rules. A field is required unless it has `optional: true` or
  `required_if: {other_field: value}` (required when `other_field` has that
  value). A rule can have `type` (`string`, `integer`, `number`, `boolean`,
  `object`, `array`, `any`), `enum: [...]`, and `description`. Other fields in
  the reply are kept. A field that is absent or null is left out of `out`.
- `read: {word: [confirm, reject]}` needs a reply that starts with one of the
  words, standing alone (`Confirmation denied` does not start with `confirm`).
  It gives `word`, `reason` and `counts` (`out.counts.reject`).
- Types are strict: `"3"` is not an integer, `true` is not `1`. A field cannot be
  named like an outcome field the engine fills in (`agent`, `text`, `ok`,
  `replies`, `counts`, `detail`), start with an underscore, or be a name that
  pydantic models already have (`schema`, `copy`, `model_config`...). A reply
  longer than 200,000 characters is not read. An empty reply is a failed call
  (`out.ok` false), never a guess.
- The engine adds the format to the agent's task from the same `read`: the JSON
  Schema (with the `required_if` rules in words) or the list of words. Set
  `instruct: false` to write it yourself. The public transcript records the
  task without it.
- A reply that cannot be read is asked again, `retry` times. The new request
  starts with what was wrong ("Your last reply could not be used (plan is
  required when action is 'propose')"), then the same task and format. After
  that `out.ok` is false and `out.detail` is `error_detail`, which can use
  `{agent}` and `{error}`.
- On a `pattern` state `read` parses the child's final answer in the same way,
  without retry and without adding a format: the child's output is its own.

**YAML notes.** `yaml.safe_load` reads YAML 1.1, where an unquoted `on`, `yes`,
`no`, `off` is a boolean. The engine accepts the key `on` either way, but a word
list needs quotes: `read: {word: ["yes", "no"]}`. The table check says so.

**Transitions.** `{when: {...}, set: {...}, goto: state}`. `when` maps a path
(`out.action`, `round`) to a value, or to operators: `eq`, `ne`, `in`,
`not_in`, `gt`, `gte`, `lt`, `lte`, `exists`, `matches` (a regular expression found anywhere in the text: `{matches: "(?i)stop"}`). All entries must hold. A
path that is not defined reads as null, and null is not greater or smaller than
anything (`gt`, `gte`, `lt`, `lte` are false). `in` and `not_in` take a list.
`set` updates variables in order: a value, `{literal: text}` (kept as written,
braces and all), `{add: n}`, `{append: x}`, or `{extend: list, as: item_template}`.
Variable names the engine fills in (`task`, `out`, `last`, `steps`, `state`,
`elapsed`, `transcript`, `transcript_rows`, `signal`, `item`, `agent`, `error`,
`regions`, `inbound`) cannot be used in `vars`.

**The message that started the turn.** `{inbound.sender}`, `{inbound.intent}`, `{inbound.id}`,
`{inbound.channel}` and `{inbound.fields.<name>}` (dots in a field name become `_`:
`x.ring.token` is `fields.x_ring_token`) are filled from what the link recorded, empty for a
turn the user started (there `{inbound.text}` is the task and `{inbound.messages}` is the task alone). `{inbound.text}` is the last waiting message without its peer label, and `{inbound.messages}` is the list of all of them (a turn can carry several messages that arrived while the agent was busy). A `run: tool` state with `tool: send` publishes to a group or a peer
without a model call.

**Templates.** `{name}` fills in a variable, `{out.text}` a path. A string that
is exactly one placeholder keeps the value's type (a list stays a list); inside
longer text it is inserted as text. Only `{identifier}` forms are placeholders,
so JSON braces in prompts stay as they are, and an inserted value is never
filled in again. Built in: `task` (the user's text), `transcript` (the public
transcript), `transcript_rows` (the same as rows), `steps`, `state` (the current
state), `elapsed` (seconds since the turn started), `out`, `last`, `signal`
(after a steer, with `signals`), and in a delegate state `agent`, plus `item` in `log_reply` and `set: extend ... as`, and
`error` in `error_detail`. Filters chain with `|`: `json`, `without:var` (drops the keys
listed in variable `var`, at any depth), `with_transcript` (prefixes the public
transcript when there is one), `or:var` (use `var` when the value is absent or
empty).

**Public transcript.** `log: each` records each request and reply as it
happens, so later speakers see them. `log: after_all` records the request and
every reply only once all agents have answered, so nobody sees another's
answer. `log_from` names the sender, `log_body` and `log_reply` the texts.
Lines read `[seq] from -> to: body`.

**Fails closed.** An unreadable reply is asked again `retry` times, then
`out.ok` is false. A state with no matching transition, an undefined variable,
an agent the entry cannot delegate to, a malformed table, and more than
`max_steps` state entries all end the turn with a `state_machine: ...` message.
Nothing is guessed. The table is checked when the turn starts, so a typo in a
key or a `goto` is reported at once.

**A pattern as the child.** `params` are the child's params, and templates in
them are filled from the machine's variables, so `params: {decider: "{judge}"}`
works. For a child `state_machine` the params are its table: its templates
are its own, and the outer variables it needs are passed with `with:
{who: "{target}"}`. Only the child's replies after the state started are
visible to it, never those of earlier states. A child that fails, or whose
answer `read` cannot parse, gives `out.ok: false`. Machines nest to depth 4.

```yaml
      negotiate:
        run: pattern
        pattern: moderated_rounds
        agents: [planner, finance, ops]
        params: {decider: planner, max_rounds: 3}
        input: "{task}"
        read: {json: {fields: {status: {enum: [committed, withheld, escalated]}}}}
        on:
          - {when: {out.status: committed}, goto: announce}
          - {goto: escalate}
```

**Parallel regions.** A `parallel` state holds `regions`: each a state table of
its own (`start`, `states`, optional `vars`) that can run `delegate`, `tool`
and `end` states. The regions advance together: their next calls go out as one
parallel batch, each region takes its reply and moves on, and so on until the
`join`: `all` (default) waits for every region to end, `any` stops at the first.
With `parallel_tool_calls` off the regions take turns, one call at a time. A
region reads the machine's variables as they were when the state started and
keeps its own changes and public transcript. The outcome `out` has `ok` (every
finished region ended well), `finished`, `unfinished` and `regions`: for each
finished region `ok`, `text`, `data` (its result, when it is JSON), `vars` and
`detail` when it failed. A region that fails ends with `ok: false`; the others
carry on.

```yaml
      check:
        run: parallel
        join: all
        regions:
          price:
            start: ask
            states:
              ask: {run: delegate, agents: [finance], input: "Price for: {task}", on: [{goto: end}]}
              end: {run: end, result: {quote: "{last.text}"}}
          stock:
            start: ask
            states:
              ask: {run: delegate, agents: [ops], input: "Stock for: {task}", on: [{goto: end}]}
              end: {run: end, result: {stock: "{last.text}"}}
        on: [{set: {quote: "{out.regions.price.data.quote}"}, goto: answer}]
```

**Signals.** `signals` is a top-level list of transitions (`when`, `set`,
`goto`) that can fire from any state. They are tried at every state boundary
before the state's own `on` rows, and after every round of a `parallel` state
(there `regions.<name>.state` and `.done` are visible). They see the variables,
`steps`, `state` (the state that just ended), `elapsed` (seconds since the turn
started), `out` at a boundary, and `signal` after a steer (`signal.text`,
`signal.sender`, `signal.source`, `signal.intent`).

```yaml
    signals:
      - {when: {elapsed: {gte: 120}}, set: {why: "out of time"}, goto: wrap_up}
      - {when: {signal.intent: steer}, set: {why: "{signal.text}"}, goto: wrap_up}
```

A signal takes effect when the running call returns; it does not cancel a call
in flight.

**Steer.** The runtime delivers a steer, as for every pattern: `after` queues
it for the end of the run, `preempt` and `replace` act on a model call that is in
flight (a `react` state, or a child pattern that calls the model), and a steer
that finds no model call in flight is queued by the runtime. The pattern decides
what a steer means. With `signals`, a steer that arrives during a run is the
variable `signal` and the run goes on: the first signal that matches moves the
machine, and if none matches the interrupted state starts again. Without
`signals`, or when no run is going on, a steer restarts the machine on the
steer text, like the other deterministic patterns. `replace` always starts a new
run on its text.

**A call that did not run.** When the kernel skips or blocks a call (an operator
HITL skip, a governance block, a blacklisted tool), the state's outcome has
`ok: false`, `skipped: true` and `detail`; the note written for the model is not
taken as the agent's reply.

#### moderated_rounds

A preset of `state_machine` for a group that must agree on one plan. Its params
fill in a fixed table, so the entry agent calls no model: code decides who
speaks, in which order, and when the group confirms. Each round sends the
request to every agent of `order`, one at a time, with the public transcript so
far (`[seq] from -> to: body`). Then the `decider` answers with one JSON action:
`continue` (with `message`, the next round's request), `propose` (with `plan`),
`withhold` or `escalate` (with `reason`). A proposed plan goes to every agent of
`confirmers`; each sees the transcript as it stood when the plan was proposed,
not the others' answers, and replies starting with `confirm` or `reject`. All
confirm: committed. A rejection starts a new round, and the next plan is a new
version. An unreadable decision or confirmation is asked once more, then ends
the run with reason `protocol_error`. For another protocol (a vote, an extra
check, a ReAct step), write the table with `state_machine`.

| Param | Default | Description |
| ------- | --------- | ------------- |
| `decider` | required | Agent that chooses the action after each round. |
| `order` | the entry's delegates minus `decider` | Speakers of each round, in order. |
| `confirmers` | `decider` then `order` | Agents asked to confirm a proposed plan. |
| `max_rounds` | `6` (0 also means 6) | A run that reaches it without a committed plan is withheld with reason `round_limit`. |
| `opening_from` | `decider` | Sender shown for the first request (the user's text). |
| `decision_instructions` | four-action text | What the decider is told before the JSON Schema of its answer, which the engine adds. |
| `confirm_question` | `Do you confirm this plan version?` | Asked after the plan. |
| `hide_from_confirmers` | `[]` | Plan keys (at any depth) left out of what confirmers see. |
| `rejected_request` | asks the group to respond to the objections | Next request after a rejection; `{version}` is the rejected plan version, and the only placeholder allowed. |
| `record_tool` | none | Tool the moderator calls once at the end with `status`, `reason`, `detail`, `plan_version`, `plan`, `confirmations`, `rounds`, `rejected_replies`. |

The reply to the user is the outcome as JSON, with the transcript.

```yaml
design_pattern:
  type: moderated_rounds
  params:
    decider: buyer
    order: [supplier_a, supplier_b, logistics]
    max_rounds: 6
    record_tool: write_commitment
```

---

### ContextManager

_Used by:_ `spec.context_manager`

Controls how conversation history stays within the model's context window. It defaults to `summarising`. The value is a plugin-name string or an object:

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `type` | `string` | mutually exclusive with `ref` | Shipped: `summarising` (alias `summarizing`), `sliding-window` (alias `sliding_window`), `stack` (alias `full-history`). |
| `ref` | `string` | mutually exclusive with `type` | Same lookup as `type` (name, alias, or plugin URN such as `mas.cm.stack`). |
| `params` | `ContextManagerParams` | no | Strategy-specific parameters. See [`ContextManagerParams`](#contextmanagerparams). |
| `memory` | `string[]` | no | Memory types to inject as context facets, such as `[semantic]`. Not used yet: the shipped context managers do not read it. |

Strategies:

- `summarising` keeps the last `keep_turns` turns verbatim. It replaces older ones with an LLM summary. This is compaction. When the summary and the verbatim turns still exceed the token budget, the oldest verbatim turns are dropped, with a warning.
- `sliding-window` drops turns older than the window.
- `stack` keeps everything, or the newest whole user turns that fit in `max_messages`.

Full reference: [context-assembly.md](context-assembly.md) and [summarization.md](summarization.md).

**Example:**

```yaml
context_manager:
  type: sliding-window
  params:
    window_size: 20
```

---

### ContextManagerParams

_Used by:_ `spec.context_manager.params`

The `ContextManagerPlugin` receives these as constructor kwargs. All fields are optional.

| Field | Type | Description |
| ------- | ------ | ------------- |
| `max_turns` | `integer` ≥ 1 | Sliding-window — maximum prior user turns; alias for `keep_turns`. |
| `window_size` | `integer` ≥ 1 | Sliding-window — alias for `keep_turns`. |
| `max_messages` | `integer` ≥ 1 | Stack context manager — cap on total past messages; it keeps whole user turns, so a turn that does not fit is dropped whole. |
| `summary_threshold` | `integer` ≥ 0 | Summarising — token estimate that triggers compaction; `0` uses the derived model context window. |
| `keep_turns` | `integer` ≥ 1, default `10` | Summarising — recent user turns kept verbatim. |
| `hysteresis_ratio` | number [0–1], default `0.1` | Summarising — reuse the cached summary until near the safety-bounded hard budget. |
| `summarizer` | string \| object | Sub-plugin: `llm` or `drop`; object form can set model and instructions. |
| `working_memory_messages` | `integer` ≥ 0 | **Deprecated, ignored.** Old count cap; overlays that set `200` still parse. |
| `trimmer` | object | Assembly-time token trimming; accepts `max_tokens`/`token_budget`, `reserve_tokens`, `safety_margin_ratio`, and `on_trim` (`warn`, the default, drops the oldest messages and logs it; `error` fails the model call instead; whatever the value, a request whose newest messages alone are larger than the window fails the call). |
| `compaction` | object | When the tool rounds of the live turn are folded and what happens when the provider refuses a prompt as too long. `in_turn`: `summarize` (default; one summary replaces the older rounds) or `trim` (the token trim drops the oldest rounds). `threshold_ratio` (default `0.8`): fraction of the input budget at which `in_turn` starts. `keep_rounds` (default `2`): newest rounds always kept verbatim. `on_provider_overflow`: `retry` (default; assemble to a smaller budget and send once more) or `fail`. See [context assembly](context-assembly.md#compaction-of-the-live-turn). |
| `working_memory_ref` | `string` | Registry ref for the working-memory context source plugin. |
The [context-manager parameter schemas](../schemas/runtime/fragments/context-manager-params.schema.yaml) define the nested `trimmer` and `summarizer` keys.

---

### MemorySeedEntry

_Used by:_ `spec.memory_seed[]`

Indexes a document into memory at startup. Use it for demos and tests that need pre-populated memory without a persistent store.
The runtime writes seeds into the agent's semantic memory store, which the `memory-search` sample tool queries. Context assembly also receives them by default. Overlay `memory_seed` patches append to the agent's existing seeds.

| Field | Type | Required | Description |
| ------- | ------ | ---------- | ------------- |
| `content` | `string` | **yes** | Document text to index. |
| `key` | `string` | no | Lookup key. |
| `source` | `string` | no | Source label / filename. |
| `id` | `string` | no | Explicit document ID. |
| `text` | `string` | no | Alias for `content`. |

**Example:**

```yaml
memory_seed:
  - source: "runbook.md"
    content: |
      ## Restart procedure
      1. Drain traffic…
```

---

### MemoryConfig

_Used by:_ `spec.memory`

Memory is stored knowledge an agent can retrieve across turns.

For working semantic memory today, use `spec.memory_seed` plus a memory tool (`memory-search` in `library-samples`).

By default, that tool keeps its store in `$XDG_DATA_HOME/mas/memory/semantic/<agent_id>.sqlite` (default `~/.local/share/mas/memory/semantic/`), so facts persist across runs.

Three forms are accepted:

| Form | Example | Description |
| ------ | --------- | ------------- |
| String shorthand | `memory: semantic` | Resolves to the corresponding plugin bundle. |
| Array shorthand | `memory: [semantic, episodic]` | Activates multiple named bundles. |
| Object form | `memory: {enabled: true, types: [...]}` | Full configuration — described below. |

**Object form fields:**

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `enabled` | `boolean` | `true` | Set to `false` to skip selecting a backend from `types`. The sample tools then use their default SQLite store. |
| `seed_in_context` | `boolean` | `true` | Include agent seed text in the prompt. Set to `false` for tool-only retrieval of agent seeds. Dataset seeds follow the dataset’s own rules. |
| `types` | `MemoryType[]` | `[]` | Ordered list of memory layers. See [`MemoryType`](#memorytype). |
| `persistence` | object | — | Session transcript persistence. See [`MemoryPersistence`](#memorypersistence). |
| `search` | object | — | Semantic retrieval configuration. See [`MemorySearch`](#memorysearch). |
| `citations` | object | — | Citation formatting for search results. See [`MemoryCitations`](#memorycitations). |
| `sync` | object | — | File-watching and re-indexing policy. See [`MemorySync`](#memorysync). |
| `overflow_retry` | object | — | Compaction retry on context overflow. See [`MemoryOverflowRetry`](#memoryoverflowretry). |
| `qmd` | object | — | QMD (Qualitative Memory Database) backend. See [`MemoryQMD`](#memoryqmd). |

#### Semantic backend selection

The seed loader and sample tools use the first semantic layer in `types`. Set its `backend` to the name of an installed memory plugin. Both open the plugin with the same constructor `params` on each operation. An unknown third-party backend raises a configuration error. With no backend selected, the tools use the agent’s SQLite store. The other memory settings below describe schema defaults.

#### MemoryType

_Used by:_ `spec.memory.types[]`

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `name` | `string` | **yes** | — | Layer name: `session` \| `episodic` \| `semantic` \| `working` \| `procedural`. |
| `backend` | `string` | no | `"in-memory"` | Backend: `in-memory` \| `file` \| `sqlite-vec` \| `redis` \| `remote_tool`, or an installed memory plugin name. |
| `params` | `MemoryBackendParams` | no | `{}` | Backend constructor kwargs. See [`MemoryBackendParams`](#memorybackendparams). |

#### MemoryBackendParams

_Used by:_ `spec.memory.types[].params`

Additional fields are passed to the selected plugin’s constructor.

| Field | Type | Description |
| ------- | ------ | ------------- |
| `path` | `string` | Filesystem path (file backend). |
| `url` | `string` | Connection URL (redis, remote_tool). |
| `api_key` | object | Credential reference, e.g. `{secret: memory-service}`. |
| `collection` | `string` | Collection / table name. |
| `host` | `string` | Hostname. |
| `port` | `integer` | Port number. |
| `database` | `string` | Database name. |

#### MemoryPersistence

_Used by:_ `spec.memory.persistence`

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `backend` | `string` | `"none"` | `none` \| `file` \| `sqlite` \| `redis`. |
| `path` | `string` | `""` | Base directory. Supports `{agent_id}` and `{session_id}` placeholders. Default: `$XDG_DATA_HOME/mas/agents/{agent_id}/sessions/`. |
| `auto_save` | `boolean` | `true` | Persist after each turn. |
| `auto_load` | `boolean` | `true` | Load session on bootstrap. |

#### MemorySearch

_Used by:_ `spec.memory.search`

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `enabled` | `boolean` | `false` | Enable semantic search injection into context. |
| `max_results` | `integer` | `6` | Maximum retrieved chunks per query. |
| `min_score` | `number` | `0.35` | Minimum similarity score threshold. |
| `chunking.tokens` | `integer` | `400` | Chunk size in tokens for indexing. |
| `chunking.overlap` | `integer` | `80` | Overlap tokens between chunks. |
| `hybrid.enabled` | `boolean` | `true` | Enable hybrid search (vector + full-text). |
| `hybrid.vector_weight` | `number` | `0.7` | Vector score weight in hybrid ranking. |
| `hybrid.text_weight` | `number` | `0.3` | Full-text score weight in hybrid ranking. |
| `hybrid.mmr_enabled` | `boolean` | `false` | Max Marginal Relevance re-ranking. |
| `hybrid.mmr_lambda` | `number` | `0.7` | MMR lambda (diversity vs relevance). |
| `hybrid.temporal_decay_enabled` | `boolean` | `false` | Apply time-decay to scores. |
| `hybrid.temporal_decay_half_life_days` | `integer` | `30` | Half-life for temporal decay. |
| `cache.enabled` | `boolean` | `true` | Cache search results. |
| `cache.max_entries` | `integer` | `128` | Maximum cached search results. |

#### MemoryCitations

_Used by:_ `spec.memory.citations`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `mode` | `"auto"` \| `"on"` \| `"off"` | `"auto"` | Citation mode: `auto` (include when useful), `on` (always), `off` (strip source info). |
| `max_snippet_chars` | `integer` | `700` | Maximum characters per search result snippet. |

#### MemorySync

_Used by:_ `spec.memory.sync`

Controls when workspace memory files (`MEMORY.md`, `memory/*.md`) are re-indexed.

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `on_session_start` | `boolean` | `true` | Re-index when a session begins. |
| `on_search` | `boolean` | `false` | Re-index before each search. |
| `interval_seconds` | `integer` | `300` | Periodic re-index interval in seconds (0 = disabled). |
| `delta_messages` | `integer` | `50` | Re-index after this many new messages. |
| `delta_bytes` | `integer` | `100000` | Re-index after this many bytes of new content. |
| `post_compaction_force` | `boolean` | `true` | Force re-index after compaction. |
| `file_watch.enabled` | `boolean` | `true` | Enable file change detection. |
| `file_watch.patterns` | `string[]` | `["MEMORY.md","memory/*.md"]` | Glob patterns to watch. |
| `file_watch.debounce_ms` | `integer` | `1500` | Debounce interval for file change events. |

#### MemoryOverflowRetry

_Used by:_ `spec.memory.overflow_retry`

When an LLM call fails because the context exceeds the window, compact and retry.

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `enabled` | `boolean` | `false` | Enable overflow detection and retry. |
| `max_retries` | `integer` | `2` | Maximum compaction + retry attempts. |
| `aggregate_timeout_seconds` | `number` | `60.0` | Maximum total time across all retries. |
| `budget_reduction_factor` | `number` | `0.7` | Multiply token budget by this factor on each retry. |

#### MemoryQMD

_Used by:_ `spec.memory.qmd`

Alternative search via external `qmd` binary (Qualitative Memory Database).

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `enabled` | `boolean` | `false` | Enable QMD as a retriever backend. |
| `binary_path` | `string` | `""` | Path to `qmd` binary (auto-detected if empty). |
| `index_path` | `string` | `""` | Path to QMD index directory. |
| `search_mode` | `string` | `"search"` | QMD search mode. |
| `max_snippet_chars` | `integer` | `700` | Maximum characters per snippet. |
| `timeout_seconds` | `number` | `4.0` | Search timeout in seconds. |

---

### WorkingMemory

_Used by:_ `spec.working_memory`

Controls whether a delegated agent keeps its committed conversation history (user and assistant turns) across separate delegation calls in one `mas-ctl` session. The key is `(session_id, agent_id)`.
The buffer lives in process only. It does not survive a restart. Only the delegation path reads it. An entry agent that the user drives directly keeps its own history across turns, whatever this field says. The runtime always rebuilds the system prompt from the manifest.

This differs from `spec.memory`, the retrieval-store subsystem (semantic, episodic, procedural search). Working memory is the raw turn buffer a delegated agent falls back on.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `persistent` | `boolean` | `true` | `true` reuses committed turn history across delegate calls in the same session. `false` clears working memory before every delegate call, for agents that must be stateless per call (a formatter or translator). |
| `compaction` | `WorkingMemoryCompaction` | — | How much history to keep as it grows. See [`WorkingMemoryCompaction`](#workingmemorycompaction). It is shorthand for `spec.context_manager`. Set `context_manager` directly for lower-level control. It wins if both are set. |

**Context ID:** the delegating agent can pass `context_id` with `task` on a `delegate_to_<agent_id>` call. It selects an independent working-memory bucket for that peer, such as `"trip-paris"` or `"trip-tokyo"` in one session. Omit it to use the session's default bucket.

#### WorkingMemoryCompaction

_Used by:_ `spec.working_memory.compaction`

| Field | Type | Default | Description |
| ------- | ------ | --------- | ------------- |
| `strategy` | `"keep_recent"` \| `"sliding_window"` \| `"summarize"` | `"keep_recent"` | Compaction strategy (see below). |
| `max_messages` | `integer` ≥ 1 | — | `keep_recent`: cap on total committed messages. |
| `window_size` | `integer` ≥ 1 | — | `sliding_window`: number of recent exchange pairs to keep. |
| `summary_threshold` | `integer` ≥ 0 | `0` | `summarize`: estimated-token threshold that triggers compaction. `0` or omitted uses the model `context_window` minus the completion reserve. |
| `keep_turns` | `integer` ≥ 1 | `10` | `summarize`: recent exchange pairs kept verbatim next to the summary. |
| `model` | `string` | — | `summarize`: model for the summary call, a `spec.models[].id` or a LiteLLM model string. |

Each strategy maps onto a context manager: `keep_recent` to `stack`, `sliding_window` to `sliding-window`, `summarize` to `summarising` ([plugin-bindings.md § Compaction](plugin-bindings.md#compaction)).

**Strategies:**

- `keep_recent` caps total messages at `max_messages`, keeping whole user turns (a turn that does not fit is dropped whole). It makes no LLM call.
- `sliding_window` keeps the last `window_size` exchange pairs. It makes no LLM call.
- `summarize` compresses older turns into one summary block and keeps `keep_turns` recent pairs verbatim. The summary uses `model` if set, else the summarizer model slot, else this agent's turn model. Without a live model, it drops older turns instead.

**Example:**

```yaml
working_memory:
  persistent: true
  compaction:
    strategy: summarize
    summary_threshold: 4000
    keep_turns: 10
```

---

### Tool

_Used by:_ `spec.tools[]`

A tool is a function the LLM can call. Three forms are accepted. You can mix them in one list.

#### Form A: manifest reference (recommended)

References a `kind: Tool` manifest file ([tool.md](tool.md)).

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `ref` | `string` | **yes** | — | Path to a `kind: Tool` manifest relative to this manifest (`./tools/calc.tool.yaml`), a `pkg://` path, or a library ref (`samples:tools/calc.tool.yaml`). `bundle://<bundle>/<tool>` passes validation but this release does not resolve it. |
| `priority` | `integer` | no | `100` | Registration priority. Higher loads first. |
| `params` | `object` | no | `{}` | Init kwargs merged into the referenced tool's `spec.impl.params`. |

#### Form B: inline anonymous

Declares a Python class, remote tool, or OpenAPI endpoint inline.

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `module_path` | `string` | **yes** | — | Dotted Python module path or relative file path (`./tools/my_tool.py`). |
| `kind` | `"python"` \| `"remote_tool"` \| `"openapi"` | no | `"python"` | Implementation kind. |
| `class_name` | `string` | no | — | Class name in the module. The runtime discovers it when omitted. |
| `priority` | `integer` | no | `100` | Registration priority. |
| `params` | `object` | no | `{}` | Tool-specific init params. |

#### Form C: semantic name

A bare string that the active infra or local tool catalog resolves (`web-search`, `calculator`, `memory-search`).

When a tool server is attached (a `ToolServerRegistry` row), a bare name that no local catalog knows is the name of a
tool the server offers, and a name with `*` or `?` (`records_search_*`) is a pattern over the names it offers. The
agent then gets only the tools it lists from that server, with the server's own schemas; a call to any other tool is
refused before it reaches the server. A listed name no server offers is an error. An agent that lists no `tools`
takes none from the server, and `"*"` lists them all next to local tools. See
[Choose what each agent takes from a server](../references/tool-server-registry.md#choose-what-each-agent-takes-from-a-shared-server).

[system-plugins.md](system-plugins.md) lists which plugins other fields imply and what each does.

**Example:**

```yaml
tools:
  - ref: ./tools/calculator.tool.yaml          # Form A
  - module_path: library-samples/tools/calc.py  # Form B
    class_name: CalcTool
  - web-search                                  # Form C
system_plugins:
  - request_human_input: {timeout: 300}
```

---

### Behavior

_Used by:_ `spec.behavior`

Flags that set which system plugins and capabilities the agent's LLM sees at run time.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `share_reasoning` | `boolean` | `false` | Planned: a sub-agent returns a short summary of how it reached its answer, next to the result. Not used yet: the schema accepts it and no shipped tool reads it. |
| `delegation_style` | `"typed"` or `"none"` | `"typed"` | Sets whether the model sees delegation tools. `typed`: one `delegate_to_<id>` tool per peer in this agent's `delegates_to`. `none`: no such tools; the peers and the send path stay, so a fixed-order design pattern can still call them. |

#### Not used yet

`share_reasoning` is the only field here that the runtime ignores.

---

### Delegation

Delegation means one agent hands a task to a peer through a tool call. In a MAS, an agent whose workflow node lists `delegates_to: [a, b]` gets one tool per peer: `delegate_to_a` and `delegate_to_b`. `delegates_to` is deprecated, still supported, no removal date.

- The runtime fixes peer IDs when it composes the MAS. The model cannot call agents outside the topology (the team shape).
- Each tool takes a `task` and an optional `context_id`.
- The peer's `spec.description` is the tool description the delegating model sees. Write it from the delegator's point of view.
- `spec.working_memory` decides whether the peer remembers earlier delegations.

A peer is declared in `spec.communication.peers`, which mas-ctl compiles from the MAS workflow ([what each agent receives](mas.md#what-each-agent-receives)). The running spec can mark a declared peer unavailable (`enabled: false`); the model is then not offered its tool and governance blocks a call to it as *unavailable*. A peer that is not declared is blocked as *undeclared*.

#### Send API

`send` is one call for Python, patterns and plugins. A **send API** is what the model gets of it as tools: a plugin (type `send_api`) listed in `spec.communication.send_api`, each a name or `{type, ...params}`. The api lists tools from the agent's *address view*: the peers it declares that are available now, and the groups it can address (its neighbors). A tool offers only addresses of that view.

| SendApi | Tools | Intent |
|---------|-------|--------|
| `delegate_to` (default) | one `delegate_to_<id>` per peer | always `task`: the peer runs the work in a context of its own and answers |
| `send` | one `send(to, message, intent)` whose `to` is any peer or group of the view | chosen by the model among `intents` (default `task`, `inform`, `publish`; the whole vocabulary is `task`, `ask`, `inform`, `steer`, `publish`) |
| `send_to` | one `send_to_<id>` per address of the view: the model picks a tool, never an address | fixed by `intent` (default `task`) |
| `roster` | `list_addresses(match?)`: the addresses you can send to now, with their descriptions | none: it sends nothing |
| `reply` | `reply(message)`: answer the sender of the message that started the turn, with no address; works from any turn, also one nobody waits for; needs no peer | `publish` to the sender (a peer, or the user's mailbox); with `to: [user]` always to the run's user, whoever started the turn (a guest that ends a multi-agent run answers the user, not the host that handed it the task) |

`reply` is how a run that spans several turns reports its result. It ends the turn: its message carries the end flag (header `x-mas-end`), so an agent's `turn_end` call does not run after it. For an agent with a `spec.turn_end`, the `send` tool also offers `end: true` for the same thing on any address (the message may then be empty); an agent without one gets the tool as before. A turn has one termination: a second one, or any send after it, is refused. Sockets are *bound* or *unbound*: a bound one fixes the address, so the model writes none (`delegate_to_<id>` and `send_to_<id>` name the peer, `reply` is bound to the sender of the message that started the turn, and a `send` over a view of one address is bound to it and its `to` is optional); an unbound one (`send` over several addresses) takes `to`. A `send` with no `to` over several addresses is refused. `reply` answers a peer over its own link; a sender that is not a peer is a user of a multiparty channel and is answered in the run's mailbox at `user:<sender>`; a turn no message started answers `user`. `mas-ctl run-mas` prints the mailbox when the run ends, after the inboxes have emptied, in the order it was said (`[user:<id>]` before the text for a named user). A design pattern can send to `user` too (`run: tool`, `tool: send`, `to: user`).

Every entry takes `peers` (the agents it offers, names or `*` patterns; absent, the declared peers) and `groups` (`declared`, the default: the groups of `spec.agency.groups`; `all`: also the ones a `count` entry or a topology shape made; or a list of group names or patterns, exactly those). `reply` takes `to: [user]` instead. `send` also takes `mode`, `name` (the tool name, default `send`; two `send` entries need two names) and `roster`: `auto` (the default) is `inline` while the agent declares at most `spec.communication.roster_inline_max` addresses (peers plus groups, 32 unless the spec says otherwise) and `tool` above it, and in that case the `roster` entry is added when the list has none; `inline` lists the addresses in the tool description; `tool` leaves the list to a `roster` entry (for a large MAS); `none` shows no list at all (the model learns the addresses from its task). `delegate_to` takes `listed: false` to own its `delegate_to_<id>` names without listing a tool for each. `mode` says whether a send ends the turn. `marker` (the default): the tool of an agent with a `turn_end` has an `end` flag, and only a send with `end: true` ends the turn; any other send informs. `pass`: the flag is always set, so every send ends the turn and the tool has no `end` option; a `task` is a delegation and waits for its answer. A send with the flag and no `intent` is an `inform`. Several entries can be listed, each restricted to some addresses, intents or tool names.

A `peers` entry that names an agent which is not a peer offers it, and a send to it is delivered. The groups a `count` entry or a topology shape makes (`worker`, `hub`, `leaves`) are not offered unless the entry says `groups: all` or lists them; the agents' design patterns still use them. A send is refused when no entry offers its address. Several entries can be listed; a send is refused when no entry offers its address. A guardrail on top is a governance plugin, not a send option.

```yaml
spec:
  communication:
    send_api:
      - {type: send, peers: [], groups: [team], intents: [publish], name: tell}
      - {type: send_to, peers: ["reviewer*"], groups: []}
      - {type: send, peers: ["guest-*"], groups: [], roster: none}
      - roster
```

With no `send_api` the agent gets `delegate_to`, and none when `behavior.delegation_style` is `none`. An agent that declares more than `roster_inline_max` addresses gets instead `delegate_to` with `listed: false` (a design pattern still calls `delegate_to_<id>`), `send` and `roster`: the model sends with `send(to, ...)` and finds the addresses with `list_addresses(match)`, so a hub of a thousand workers does not put a thousand tools or names in the prompt. In a MAS that declares `spec.topology` the default is `send` (and `delegate_to` for an agent that has `delegates_to` links, which is deprecated). `send_api: []` offers the model no tool. A send API is checked when the MAS is compiled: an unknown name or a parameter it does not read is refused. The intent travels with the message and the receiving agent's receive API plugin acts on it: the vocabulary is `task`, `ask`, `inform`, `steer` and `publish`. With the default receive API a `task` or `ask` runs a turn and answers, an `inform` runs one when the agent is idle and waits in the inbox when it is busy, a `publish` always waits in the inbox, and a `steer` joins the running turn.

A MAS can give send APIs to its agents in one place: `spec.send_api`, rows `{type, agents, ...params}` (see [MAS](mas.md#send-api)). An agent's own list replaces the rows that apply to it; `"$add"` in the list keeps them at that position.

#### Subagents are addresses

`create_subagent(template, task)` runs a template for one turn and removes it. With `keep: true` on the `subagents` plugin it takes optional arguments:

| Argument | Effect |
|----------|--------|
| `keep` | keep the subagent alive after its turn; the result states its address |
| `name` | the address is `<you>-<name>`; absent, an id is generated (`<you>-<template>-<n>`) and returned in the result. Implies `keep` |
| `group` | the group a kept subagent joins; absent, the manifest's `group` setting of the `subagents` plugin (default `subagents`) |
| `background` | return at once; the answer arrives in your inbox as a `publish` from the subagent. Implies `keep` |

A kept subagent is in your address view and in its group, so it appears in `list_addresses`, gets a `delegate_to_<id>` or `send_to_<id>` tool or answers `send(to=id)` like a peer, and sending to the group reaches every member. Sending to it continues its conversation; `stop_subagent(id)` releases it (and cancels a background run) and ends the subagents it keeps itself. When the run ends every kept subagent is ended the same way. Spawn count and depth budgets apply as before. Addresses of kept subagents need the MAS communication stack (`mas-ctl run-mas`).

#### Receive API

The receiving half is a plugin too (type `receive_api`, `spec.communication.receive_api`, a name or `{type, params}`). It decides what happens to each message that arrives, as one action of a closed set: `drop`, `decline`, `queue` (at the head, the tail or an index), `start` a turn (in a new context, or in the one the plugin found by id), `steer` the running turn or `forward` to another agent. The intent of the message is advisory: the plugin may follow it or not. Absent, compile fills `{type: on-delegation, params: {when_busy: queue}}`: a call starts a turn, a second call waits in the inbox instead of failing busy. Installed: `on-delegation`, `inbox` (a waiting message starts a turn), `priority` (`inbox` with a queue ordered by `x.priority`), `hybrid` (on-delegation plus a filter), `tool` (the model reads the inbox; `when_busy` is `queue` only) and `forward` (a dispatcher without a model). See [Inbox](../references/inbox.md).

#### Sending to a group

A pattern or a Python `send` call can name a **group** instead of one peer. The group is resolved when the send happens, from the running spec: a member that is not a declared peer, or that was taken away (`enabled: false`), is skipped. A group cannot have the name of an agent or of one of its peers (`mas-ctl` refuses it). `delegate_to_<id>` stays one tool per peer; the `send` send API ([above](#send-api)) offers the groups to the model. `mas-ctl` writes `communication.groups` from `spec.agency.groups`, the `count` groups and the groups a topology publishes: every group whose members are all the agent's peers, and every group the agent is a member of and has a peer in (with the members that are its peers only: a send reaches no other, so a thousand workers do not each hold a list of a thousand). A send to a group name reaches the members that are its peers. With intent `publish` the message is queued in each member's inbox and no turn waits for it.

```yaml
spec:
  communication:
    peers: [worker-1, worker-2, worker-3]
    groups: {worker: [worker-1, worker-2, worker-3]}   # written by mas-ctl: groups it reaches whole or belongs to
    address:                                           # this sender's policy, per group
      worker: round_robin                              # or {kind: round_robin, params: {}, seed: 0, deadline_s: 30}
```

`address` names a `comm_pattern` plugin, per group. The policy is the sender's: one group can be broadcast to by one agent and given to one member at a time by another. Default `all`.

| `kind` | Receives the send |
| --- | --- |
| `all` | every member |
| `round_robin` | one member per send, in turn: the n-th send to the group in the session goes to member `n mod size`. The count is part of the checkpoint, so a restored run goes on where it was. |

A group **task** returns one line per member of the expected set (the members the policy picks), in group order, so the caller always knows who answered and who did not: `[member] <reply>`; `[member] dropped` (its receive API dropped it); `[member] [send] declined: <reason>` (its receive API declined); `[member] [send] no answer within Ns` (the policy's `deadline_s` passed; no deadline when absent); `[member] [send] failed: ...`. Channel-style delivery that cannot tell who received the message is `publish`, which needs no answer. If the send is cancelled, the sender stops waiting for the other members; a message the inbox already admitted keeps its turn to the end. `address` that names no installed pattern, has a `params` that is not a mapping, a `seed` that is not an integer or a `deadline_s` that is not a positive number, is an error in `mas-ctl`, and a `[send] group ...: ...` reply at send time.

A pattern is a pure function of the group, the key (`context_id`, else the message), the seed and the count of sends so far. To write one, subclass `CommPattern` from `mas.library.standard.lib.comm_pattern`, set `kind` and `allowed` (the parameters it reads), return a `Selection` from `choose`, and register it as a `comm_pattern` in your library's `library.yaml`.

A fixed-order pattern can address a group: `design_pattern: {type: deterministic_parallel, params: {group: workers}}` sends the task once to the group name, and the sender's `communication.address` for that group decides who receives it (`params.address: round_robin` is written there by mas-ctl; a declared `communication.address` wins). Without `group` it sends the task to every peer. `labs/agent-count.lab` has an arm for each.

Topology and workflow modes: [mas.md](mas.md#workflow).

---

### GovernanceBinding

_Used by:_ `spec.governance`

An ordered plugin chain. BLOCK stops it and ALLOW continues. Full page: [governance.md](governance.md). Retry, circuit-breaker, and `error_policy` defaults: [reliability.md](../references/reliability.md).

Each entry is a bare plugin id or a single-key config object. `error_recovery_plugin` is YAML shorthand that installs that plugin on the ingress chain (one classifier). `error_policy` is that plugin's config. The kernel only applies the `GovernanceAction` the plugin returns.

```yaml
governance:
  - gov_no_undeclared_tool
  - retry_on_error:
      error_recovery_plugin: retry_on_error
      error_policy:
        transient: retry
        fatal: block
```

---

### LlmBinding

_Used by:_ `spec.llm`

**Deprecated** compatibility block for engine overrides. Prefer `spec.models[]`. `llm` remains so existing overlays can still patch provider and sampling hints.

| Field | Type | Description |
| ------- | ------ | ------------- |
| `model` | `string` | LiteLLM-style model string override. |
| `provider` | `string` | Engine provider hint (`mock`, `openai`, `azure`, …). |
| `temperature` | `number` [0–2] | Sampling temperature override. |
| `max_tokens` | `integer` ≥ 1 | Maximum output tokens override. |
| `reasoning`, `extra` | — | Same meaning as on a [`ModelEntry`](#modelentry). |

`llm` also accepts every sampling field that [`ModelEntry`](#modelentry) lists.

**Example:**

```yaml
llm:
  provider: mock
```

### Budget

_Used by:_ `spec.budget`

**Deprecated.** Call ceilings are the `budget` governance plugin (same two fields), named in a [Control](control.md)
`spec.governance`. A leftover `spec.budget` becomes a `budget@v1` entry at load with the same ceilings, and `mas-ctl validate` warns once.
The runtime holds no budget logic. See the `budget` row in [governance.md](governance.md).

Call-count ceilings for a run. Omit a field, or the whole object, for no limit. That is the default.

| Field | Type | Required | Default | Description |
| ------- | ------ | ---------- | --------- | ------------- |
| `max_llm_calls` | `integer` ≥ 0 | no | unset | Maximum LLM calls allowed in a run. |
| `max_tool_calls` | `integer` ≥ 0 | no | unset | Maximum tool calls allowed in a run. |

**Example:**

```yaml
budget:
  max_llm_calls: 50
  max_tool_calls: 100
```

### ControlBinding

_Used by:_ `spec.control`

**Deprecated.** The destination of `retry` and `circuit_breaker` is the infra pipeline (where the LLM cache, scheduler and fault injection already are); they keep working here until the next release moves them. `budget` and `rate_limiter` are read by nothing, and `mas-ctl validate` warns about them.

Control-plane knobs:

- `retry` is applied by the runtime reliability layer (LLM HTTP and tool dispatch).
- `circuit_breaker` loads a library plugin (default `threshold`).
- `budget` and `rate_limiter` are accepted by the schema and read by nothing. Call, token and cost ceilings are the `budget` governance plugin in a [Control](control.md).

Set a key to `null` to disable it. Full tables: [reliability.md](../references/reliability.md).

| Key | Fields | Description |
| ----- | -------- | ------------- |
| `budget` | `max_tokens: integer`, `max_cost_usd: number` | Read by nothing here. Token and cost limits are enforced by the `budget` governance plugin in a [Control](control.md) (`max_tokens`, `max_cost_usd`; see [budget.md](https://github.com/ioc-project/mas-lab/blob/main/library-standard/src/mas/library/standard/plugins/governance/budget.md)). |
| `retry` | `llm` / `tools`: `max_attempts`, `backoff_s`, `backoff_multiplier`, `jitter`, `retry_on`, `require_idempotent`, `max_backoff_s`, `honor_retry_after`, `max_retry_after_s` | Infra re-issue budget. LLM default 4 attempts on `transient`+`unavailable` (429/5xx, timeout, connect-refused); tools 2 attempts on `transient`+`unavailable` when idempotent. |
| `circuit_breaker` | `plugin`, `enabled`, `failure_threshold`, `reset_timeout_s`, `on`, `probe` | Off unless this key is present. Loads the `threshold` circuit-breaker plugin. |
| `rate_limiter` | `requests_per_minute: integer` | Planned LLM call-rate limit. Not used yet. |

#### Not used yet

`control.budget` and `control.rate_limiter` are accepted by the schema and read by nothing. Token and cost limits are the `budget` governance plugin (`max_tokens`, `max_cost_usd`) in a Control; there is no rate limiter key.

Failure classes used by `retry_on` and `on`: `transient`, `unavailable`,
`application`, `fatal` ([reliability.md § Failure classes](../references/reliability.md#failure-classes)).

**Example:**

```yaml
control:
  budget:
    max_tokens: 50000
  retry:
    llm:
      max_attempts: 4
      retry_on: [transient, unavailable]
  circuit_breaker:
    failure_threshold: 5
    reset_timeout_s: 30
    "on": [unavailable]
  rate_limiter:
    requests_per_minute: 30
```

`error_policy` and `error_recovery_plugin` live on a governance stanza, not under `control`. See [reliability.md](../references/reliability.md#specgovernanceerror_policy-error_recovery_plugin).

---

### ObservabilityBinding

_Used by:_ `spec.observability`

Leftover Agent `spec.observability` is deprecated and still applied when no matching Control names observability. Live observability is a Control set. Every sink sees every event: it is a sequence, not a chain. Two sinks ship:

- `native` writes `events.jsonl` (from `library-standard`).
- `otel` exports OpenTelemetry spans (from `library-telemetry`).

Each entry is a bare plugin id or a single-key config object:

```yaml
observability:
  - native                                 # bare id — defaults
  - native:                               # with config
      path: ./traces
      events_file: events.jsonl
  - otel:
      output_path: ./otel-traces
      otel_file: spans.json
```

| Sink | Option | Description |
|------|--------|-------------|
| `native` | `path`, `events_file` | Output directory and file name for `events.jsonl`. |
| `native` | `categories` | Filters which record categories (`control`, `tool`, `model`, `execution`) are written: a list of prefixes, or `{include, exclude, enable, disable}`. Sinks still receive every event. |
| `otel` | `output_path`, `otel_file` | Where span JSONL is written (default next to `events.jsonl`). |
| `otel` | `otlp_endpoint` | Plain overlay URL for the OTLP collector; omit for file export only. |
| `otel` | `headers` | Headers for every OTLP export request: name to a string or a SecretRef (`Authorization: {secret: {name: otlp, prefix: "Bearer "}}`). A credential header (`Authorization`, `X-Api-Key`, `Cookie`, ...) must be a SecretRef; a plain string there is refused. Revealed when the exporter is built, so a rotated secret reaches the next run. `OTEL_EXPORTER_OTLP_HEADERS` is not read: entry points drop it (and `OTEL_EXPORTER_OTLP_{TRACES,LOGS}_HEADERS`) from the process. The OpenTelemetry SDK merges those variables into every export, so a program that embeds the plugin without a MAS Lab entry point must not set them. |
| `otel` | `app_name` / `mas_id` | Declared MAS name, used as the service identity (not a path). `service_name` is ignored. |
| `otel` | `converter_profile`, `realtime`, `extensions` | Span conversion profile (default `observe_sdk`), live incremental export (default `false`), and MAS span extensions. |

A `dispatch` entry is not a sink: it sets how the sinks are fed (each sink has its own bounded queue and worker, so a slow sink waits alone):

```yaml
observability:
  - native
  - dispatch: {capacity: 5000, overflow: drop_oldest, timeout_s: 2}
```

<!-- schema-fields: runtime/fragments/observability-binding.schema.yaml#/items/oneOf/1/properties/dispatch -->
| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `capacity` | `integer` | no | `100000` | Length of the queue each sink has. |
| `overflow` | `drop_oldest` \| `block` \| `fail` | no | `"drop_oldest"` | What a full queue does. `drop_oldest` drops the oldest record and counts it, `block` makes the producer wait, `fail` raises an error. |
| `timeout_s` | `number` \| `null` | no | `null` | A delivery to a sink that takes longer than this is counted as timed out and left behind. Null: no limit. |
<!-- /schema-fields -->

A sink that dropped, failed on or timed out on records is never silent: `sink_drops` on the call-end record, one `sink_losses` record when the run closes, and `sink_drops` in the `result.json` of a `--run-dir` run.

Unknown plugin ids fail at load time. `spec.observability` is deprecated: a [Control](control.md) the Flavour attaches replaces it. A run that sets none records native events. `--control off` turns recording off. Walkthrough: [Tutorial 8](../tutorials/08-telemetry/README.md).

---

## Schema source

```bash
# From installed package
python -c "from mas.lab.schemas.paths import runtime_schema_dir; print(runtime_schema_dir() / 'agent.schema.yaml')"

# From Web UI / controller (default port 8090)
curl http://localhost:8090/api/schemas/agent
```

---

## See also

- [Governance](governance.md) — chain and plugins (`spec.governance`)
- [Reliability](../references/reliability.md) — retries, circuit breaker, defaults, logging
- [MAS manifest](mas.md) — topology, transport, and delegation
- [Overlay manifest](overlay.md) — overrides
- [Tutorial: building an agent](../tutorials/01-building-an-agent/README.md)
- [Design patterns](#designpattern): `spec.design_pattern` on agents
