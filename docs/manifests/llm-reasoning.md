<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# LLM reasoning / thinking

The `reasoning` block of a model entry (`spec.models[].reasoning` on [`kind: Agent`](agent.md)) controls how a reasoning model thinks before it answers.
Reasoning models include OpenAI o-series and GPT-5, Gemini 2.5, DeepSeek-R1, gpt-oss, and Qwen3.
They spend **hidden thinking tokens** (chain-of-thought, CoT) before the visible answer.
The runtime keeps those tokens out of working memory, so they never look like the assistant reply.

Set `reasoning` to change the effort, cap the thinking budget, or choose whether the model's thoughts appear in the message.
The thinking budget (reasoning budget) is the maximum number of thinking tokens a model may spend.

```yaml
spec:
  models:
    - model: gpt-5
      reasoning:
        effort: low
```

Schema: `agent.schema.yaml`.
Protocol plugin: OpenAI-compatible Chat Completions (`OpenAILLMProvider`).

## Contents

- [Spec vs contract vs catalog](#spec-vs-contract-vs-catalog)
- [What the APIs expose](#what-the-apis-actually-expose)
- [Spec surface](#spec-surface-specmodels)
- [Why cache replay is unrelated](#why-cache-replay-is-unrelated)
- [Examples](#example)

## Spec vs contract vs catalog

An *overset* is the union of the fields that different vendors accept.
Each backend receives only the subset it supports.

- **Spec** (`spec.models[]`) is the static overset: sampling, `reasoning`, and `extra`, a passthrough for vendor fields the spec does not name.
- **Contract** (`LLMProvider.achat_completion`) is the per-call overset: `stream`, `stream_options`, `tool_choice`, `extra_body`, `extra_headers`, `extra_query`.
- **Catalog** ([llm-model-catalog.md](llm-model-catalog.md)) holds per-model `default`, `min`, `max`, `enum`, and `supported`, like context-window tables.

Unknown models are not deny-by-default.
For known models, the runtime omits fields that the backend does not advertise.
This keeps Azure from returning HTTP 400 on a nested `reasoning` object.

## What the APIs actually expose

These are the knobs that vendors document.
Named spec fields are the portable overset.
Anything else goes in `spec.models[].extra` or `extra_body`.

| Knob | OpenAI Chat Completions | OpenAI Responses | LiteLLM / OpenRouter | Ollama | Anthropic | Gemini |
|------|-------------------------|------------------|----------------------|--------|-----------|--------|
| Effort / depth | `reasoning_effort`: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `reasoning.effort` plus `reasoning.mode` (`standard` / `pro`, GPT-5.6) | `reasoning.effort` (alias `reasoning_effort`) | `think`: `true`/`false` or `low`/`medium`/`high` | adaptive thinking; effort mapped by LiteLLM | `thinkingConfig.thinkingBudget` |
| Thinking-token budget | billed inside `max_completion_tokens` (not a separate field) | `max_output_tokens` | `reasoning.max_tokens` | not a token budget | `thinking.budget_tokens` | `thinkingBudget` (0 = off) |
| Hide CoT from the message | hosted models already omit raw CoT | opaque `reasoning` items; optional `encrypted_content` | `reasoning.exclude: true` (OpenRouter convention) | `message.thinking` is separate; Chat Completions `exclude` is incomplete | thinking blocks | `includeThoughts` |
| Answer token cap | `max_completion_tokens` on reasoning models (`max_tokens` is rejected) | `max_output_tokens` | either | `num_predict` | `max_tokens` includes thinking | `maxOutputTokens` |

### Vendor-specific knobs on the spec

Three knobs are Responses-only or unofficial on Chat Completions.
Each is a named spec field and is catalog-gated.

| Field | Caveat | Behaviour |
|-------|------------------------|-----|
| `reasoning.mode` (`standard` / `pro`) | GPT-5.6 Responses; may return 400 on `api.openai.com` Chat Completions | Sent as `reasoning.mode`. |
| `reasoning.include` (e.g. `reasoning.encrypted_content`) | Responses multi-turn encrypted CoT | Sent as top-level `include`. |
| `reasoning.think` | Ollama / vLLM / gpt-oss; LiteLLM's OpenAI wrapper rejects top-level `think` | Ollama keeps `think`. Native vLLM flattens it to `chat_template_kwargs.enable_thinking` in the JSON body. |

[llm-model-catalog.md](llm-model-catalog.md) lists per-model defaults, maxima, and support.
`llm-sampling.schema.yaml` defines the sampling overset (temperature, top_p, min_p, and others).

## Spec surface (`spec.models[]`)

```yaml
models:
  - id: main
    model: gpt-5
    kind: openai
    temperature: 0.7
    max_tokens: 2000          # answer budget (see mapping below)
    reasoning:
      effort: low             # none | disable | minimal | low | medium | high | xhigh | max
      budget_tokens: 1024     # optional thinking-token cap
      exclude: true           # default; omit CoT from the assistant message
      mode: standard          # optional; Responses / LiteLLM
      think: true             # optional; Ollama / vLLM
      include:                # optional; Responses-style extras
        - reasoning.encrypted_content
```

| Field | Default | Effect |
|-------|---------|--------|
| `reasoning.effort` | omitted | Sent as Chat Completions `reasoning_effort`. `none` / `disable` turn thinking off where the backend allows it (GPT-5.1+, Ollama via LiteLLM). gpt-oss cannot fully disable thinking: use a low effort and `exclude`. |
| `reasoning.budget_tokens` | omitted | Sent as `reasoning.max_tokens` (OpenRouter / Anthropic style). Catalog-gated. Independent of `max_tokens`. `0` means "no thinking budget" on Gemini via LiteLLM. |
| `reasoning.exclude` | **true** | MAS strips `reasoning`, `reasoning_content`, and `thinking` fields, and `<think>` / `<thinking>` blocks, from the assistant message and from streamed `content` deltas. Local stripping always applies. When the spec sets `exclude` explicitly and the catalog allows it, the plugin also sends `reasoning.exclude` for proxies that follow the OpenRouter convention. Official OpenAI Chat Completions may reject that extension, so the plugin does not send it otherwise. |
| `reasoning.mode` | omitted | Sent as `reasoning.mode` (`standard` / `pro`). Catalog-gated. |
| `reasoning.think` | omitted | Sent as top-level `think` (Ollama). When the catalog entry sets `defaults.think.chat_template_kwargs: true` (vLLM-served gpt-oss, Gemma), it is sent as `extra_body.chat_template_kwargs.enable_thinking` instead, and string values also set `thinking_level`. Catalog-gated. LiteLLM's OpenAI-compatible endpoint often rejects both forms. |
| `reasoning.include` | omitted | Sent as top-level `include` (e.g. `reasoning.encrypted_content`). Catalog-gated. |

On a model listed in the [catalog](llm-model-catalog.md), omitted `effort`, `budget_tokens`, `think`, and `mode` take the catalog `defaults`.
The runtime clamps `budget_tokens` to the catalog `min` and `max`.
It drops fields that the catalog does not mark as supported from the request.

### Token fields

When `effort` is set, is not `none` or `disable`, and is sent, the OpenAI plugin sends `max_completion_tokens` (the o-series and GPT-5 Chat Completions field).
It omits `max_tokens`, which those models reject.
Models whose catalog entry sets `reasoning.max_completion_tokens: {supported: false}` keep `max_tokens`.
The shipped Gemini, Llama, gpt-oss, and Gemma entries do this.

The value is still `spec.models[].max_tokens`, the **answer** budget.
OpenAI bills hidden reasoning inside it.
`budget_tokens` is the extra cap for backends that expose a separate thinking budget.
An explicit `max_completion_tokens` wins over this mapping.
The request never carries both fields, and carries neither when no limit is configured.
Defaults, ceilings, and `on_truncation` are in [agent.md: Output-token limits](agent.md#output-token-limits).

On the wire, the OpenAI plugin sends the effort as the top-level Chat Completions field `reasoning_effort`.
The nested `reasoning` object it sends carries only `budget_tokens`, `exclude`, and `mode`.
Strict OpenAI and Azure Chat Completions return HTTP 400 on an unexpected nested `reasoning` object, so effort is not duplicated inside it.

## Thinking on Anthropic, Bedrock and Gemini

The `anthropic`, `bedrock`, `gemini` and `vertex` layers build the vendor's thinking request from the same `reasoning` block.
How depends on the model's `thinking_mode` in the [catalog](llm-model-catalog.md):

| `thinking_mode` | Request |
|-----------------|---------|
| `adaptive` | Anthropic `thinking: {type: adaptive}` plus `output_config.effort` (`minimal` is sent as `low`) |
| `always_on` | Only `output_config.effort`: the model always thinks and cannot be switched off |
| `budget` | Anthropic `thinking: {type: enabled, budget_tokens}`; Gemini `thinkingConfig.thinkingBudget`. The budget is `budget_tokens`, else 4000 / 10000 / 16000 / 32000 for `low` / `medium` / `high` / `xhigh`, and on Anthropic stays at least 1024 below `max_tokens` |
| `level` | Gemini `thinkingConfig.thinkingLevel`: `low` for `low` and `medium`, `high` for `high`, `xhigh` and `max` |
| `none` | Nothing is sent |

A model the catalog does not list is treated as `adaptive`, or as `budget` when `budget_tokens` is set.
Effort `none` or `disable` (or `think: false`) sends no thinking request.
With thinking on, Anthropic rejects `temperature`, `top_p`, `top_k` and a forced `tool_choice`, so they are not sent.
`exclude: false` also asks for the thought text (`display: summarized` on Anthropic, `includeThoughts` on Gemini) and returns it as `reasoning`.

**Tool turns and signed state.**
These vendors require the signed thinking blocks (Anthropic, Bedrock) or thought signatures (Gemini) of a tool-calling turn to be sent back verbatim with its tool results.
The layer returns them in the completion's `provider_state`, the kernel stores that opaque mapping on the assistant tool-call message, and the same layer reads it on the next request.
Nothing else reads it, and it never enters observability events or token counts (see [context-management.md](../references/context-management.md)).
If a tool turn of the current loop has no stored state (a session resumed from before this was recorded), the request goes out with thinking left off rather than failing.

A failed tool result carries `is_error: true` on its message; Anthropic sends it as `is_error`, Bedrock as `status: error`, Gemini as `{error: ...}`.

## Why cache replay is unrelated

Offline CI replays a stored assistant message after sanitization.
Configure reasoning on the **live** protocol plugin, then record.

## Example

Keep thinking cheap and never show CoT:

```yaml
spec:
  models:
    - model: gpt-5-mini
      kind: openai
      max_tokens: 1500
      reasoning:
        effort: low
        exclude: true
```

Cap Gemini-style thinking tokens through an OpenAI-compatible proxy:

```yaml
spec:
  models:
    - model: gemini-2.5-pro
      kind: openai
      max_tokens: 2048
      reasoning:
        budget_tokens: 512
        exclude: true
```

### Overlays

Agent overlays can patch `spec.models[]`.
The patch deep-merges by `id`, then `model`, then `main`.
Connection fields (`api_base`, `api_key`) stay infra-only.

```yaml
kind: Overlay
spec:
  target:
    kind: Agent
  patch:
    models:
      - id: main
        reasoning:
          effort: low
          budget_tokens: 512
          exclude: true
          think: true
```

## Changing it while the agent runs

`spec.models[].reasoning.effort` is the value the agent **starts** with.
A plugin that is allowed to may change it, and `reasoning.budget_tokens`, `temperature` or any other model setting, while the session lives.
The change is a running-spec change, so it is gated, checked and recorded like any other:
see [Changing a live session](../references/live-changes.md).

A design pattern that wants a higher effort for its planning step declares the path in its library row:

```yaml
- type: design_pattern
  name: plan_then_act
  attributes:
    effects:
      writes: [".agent.spec.models[*].reasoning.effort"]
```

and changes it through its own handle, which can change nothing else:

```python
control = ctx.handles.plugin_control("design_pattern", "plan_then_act")
control.set_spec_values(ctx.handles.session_id, changes={".agent.spec.models[main].reasoning.effort": "high"}, reason="plan step")
```

- The new value applies from the **next** model call. A call in progress finishes with the value it started with.
- The value is checked first, with the same check `mas-ctl validate` runs on a manifest: it must be one of the efforts, and the model must support it ([catalog](llm-model-catalog.md)).
  A value that fails is rejected and never becomes a spec revision.
- Several values in one call change together, in one revision, or not at all.
- Each call's record carries the effort it was sent with, and the LLM cache key includes it, so a replay reproduces the sequence.

## Deprecated

- `reasoning_effort: low` on a model row is the old spelling of `reasoning.effort: low`. It still works and warns once. If you set both, the nested object wins. See [Deprecations](../references/deprecations.md).
- `spec.llm.reasoning` (and overlay `patch.llm.reasoning`) is still read, only when the matching `models[]` entry has no `reasoning` block.

## See also

- [llm-model-catalog.md](llm-model-catalog.md): per-model defaults, maxima, and support
- [Agent manifest](agent.md#modelentry): the full `ModelEntry`
- [Summarization](summarization.md): token thresholds and the summarizer model
