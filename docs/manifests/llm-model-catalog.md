<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# LLM model catalog

The **LLM model catalog** (`kind: LlmModelCatalog`) records per-model facts: **context window** (the maximum tokens a model reads in one request), **max output**, **defaults**, **allowed settings**, optional **pricing**, and optional **modalities**.
Read this page to learn which settings the runtime sends for a known model, or to edit the catalog when you contribute a model.

The runtime ships a curated YAML as package data.
No manifest field or CLI flag loads a different catalog file.
To override limits for one deployment, set infra `spec.models.generation` (`context_window`, `max_output_tokens`, `pricing`).
See [infra.md: LLM output-token policy](infra.md#llm-output-token-policy).

```yaml
apiVersion: mas/v1
kind: LlmModelCatalog
metadata:
  name: standard
  version: "2026.9.2"
spec:
  models:
    gpt-5:
      aliases: [openai/gpt-5]
      context_window: 400000
      max_output_tokens: 128000
```

## Naming

A catalog id is the model's own name. It never carries the provider that serves it.

| Kind | Id | Example |
|------|----|---------|
| Open-weight model | its Hugging Face repo id, as written there | `google/gemma-4-26B-A4B-it`, `openai/gpt-oss-120b` |
| Vendor-hosted model | the vendor's name | `gpt-4o`, `claude-haiku-4-5` |

Every other spelling is an alias: the short name an agent writes (`gemma4`), a provider's name for it
(`azure/gpt-4o`, `bedrock/global.anthropic.claude-haiku-4-5-...`), a gateway's own name (`gemma-worker`). Lookup
ignores case, and a provider prefix falls away (`azure/gpt-4o` is `gpt-4o`). A vLLM server lists the repo id, so a
model served by plain vLLM needs no alias.

The same model differs by provider in its window, output limit and price (models.dev lists `gemma-4-31b` with
100k, 131k and 262k windows on different providers). The catalog holds the model's own values. What one provider
changes is set on the infra: `models.generation` for every model of an endpoint, a `models.served` row for one.
A gateway that reports what it serves (LiteLLM `model/info`) needs no row: see
[infra.md: Served models](infra.md#served-models).

## Describing your own models

A model the shipped catalog does not know (one on your local cluster, one you fine-tuned or trained) is described
in a file of a library: `models/<name>.yaml` at the root of any library (an installed one, one on the workspace
`manifest_libraries` path, or a lab's own library). The file has the same shape as the catalog, and `mas-ctl validate`
and a run read it, so no Python and no edit of the shipped catalog is needed.

```yaml
# my_lab/models/sre.yaml
apiVersion: mas/v1
kind: LlmModelCatalog
metadata: {name: sre-models, version: "1"}
spec:
  models:
    acme/gemma-4-sre-ft:          # its own name: an org/name id, never the provider or the cluster
      extends: gemma4             # start from the base model's entry
      aliases: [sre-ft]
      context_window: 32768       # only what training or serving changed
      defaults: {temperature: 0.2}
```

`extends` takes a catalog id or alias (or an earlier entry of the same file). The entry states only what differs:
every field it gives replaces the base's, and `defaults`, `settings` and `pricing` merge key by key. An unknown base
is an error that names the file. An entry with the id of a known model replaces it, which is logged.

When several libraries describe models, the one found first in the library search order (lab, workspace, installed)
wins. A file is read once per process. Serve the model with an infra row as usual
([infra.md: Served models](infra.md#served-models)); the row's `model` is this id.

Schema: [`llm-model-catalog.schema.yaml`](../schemas/runtime/llm-model-catalog.schema.yaml).
Data: `library-standard/src/mas/library/standard/lib/llm/data/llm-model-catalog.yaml` (`metadata.version`).
Loader: `mas.library.standard.lib.llm.catalog`.

## Why a curated catalog

The closest reusable community tables are [models.dev](https://models.dev) (MIT, `https://models.dev/api.json`, `Copyright (c) 2025 models.dev`) and [LiteLLM `model_prices_and_context_window.json`](https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json) (MIT).
They are large, change often, and are not a MAS schema, so the runtime does not import them wholesale.
The catalog lists both under `spec.sources` with `reusable: true`.
models.dev is third-party data, not an open standard; how MAS-Lab uses it is on [Open standards — Other useful references](../standards/index.md#other-useful-references). The MIT notice is in `NOTICE` at the repository root.
Refresh curated numbers and modalities with `python scripts/sync_model_catalog.py` (optional `--from-file` for a saved `api.json`; `--check` exits non-zero when the file would change).
The tool writes only `context_window`, `max_output_tokens`, `modalities`, and `pricing`. It never touches aliases, apis, defaults, settings, `thinking_mode`, or `max_thinking_tokens`.
A sync unions `modalities` with the list already on the row, so a curated token such as `pdf` stays when models.dev omits it. An empty incoming list does not write `modalities` onto a row that omitted the field.

## Model data: prompt-cache facts for many models

The curated catalog lists a few dozen models. `library-standard/src/mas/library/standard/lib/llm/data/llm-model-data.json` covers several thousand and says two things about each model: how it caches a prompt, and its context window (LiteLLM `max_input_tokens`, models.dev `limit.context`). The window is read only for a model the catalog does not list and the spec gives no window for. It is shipped inside `mas-runtime`, not a separate package.

For each model it holds, when a source says so:

| Field | Meaning |
| --- | --- |
| `caching` | The provider supports prompt caching for this model. |
| `mode` | `explicit`: the caller marks where the cached prefix ends (a marker in the request). `automatic`: the provider caches a long enough shared prefix by itself. |
| `min_tokens` | The shortest prefix the provider will cache. |
| `price` | Cache `read`, `write` and `write_1h` price, USD per million tokens. |

It merges three sources, and for each field the first one that has it wins:

1. **Our facts**, `llm-model-facts.yaml`: how each provider caches (for example `anthropic` and `bedrock` are `explicit`, `openai` and `azure` are `automatic`). Add a row there when you know a fact and can name where it is written. A provider you leave out has no `mode`.
2. **LiteLLM**: `supports_prompt_caching`, the breakpoint flags (a flagged model is `explicit` whatever its provider says), `prompt_cache_min_tokens` and the cache prices.
3. **models.dev**: cache prices for a model LiteLLM does not list.

A cache price does not prove a mode: some `automatic` models also carry a write price in LiteLLM.

Refresh the file with `python scripts/sync_model_data.py` (`--check` exits 1 when it would change; `--from-litellm` and `--from-modelsdev` read saved copies). The file records each source's `sha256` and a date version (`2026.12.15`); a run that changes nothing keeps the file. The runtime never fetches either source. The `Model data` workflow (weekly, and by hand from the Actions tab) runs it and opens one pull request, `automation/model-data`, when the file changes; nothing merges without a review.

The data changes one default. A model the curated catalog does not list gets the default cache markers only where the data says `explicit`; where it says `automatic` or no caching it gets none. A model in neither gets the protocol default, as before. A `prompt_cache_breakpoints` value in the spec always applies. See [LLM prompt cache](llm-prompt-cache.md#catalog-gating).

### The facts a run decided on

`mas-ctl compile` writes, under each model row that names a model, a `model_data` record: the facts of that model, the version of the data they came from, and the default cache markers decided on them.

```yaml
models:
  - id: main
    model: us.anthropic.claude-sonnet-4-5-20250929-v1:0
    model_data:
      data_version: 2026.12.15
      caching: true
      mode: explicit
      min_tokens: 1024
      prompt_cache_breakpoints: {system: true, tools: true, messages: 2}
      decided_by: model data
```

`decided_by` names the source: `model catalog`, `model data`, `spec.models[].prompt_cache_breakpoints` (your own value, which then is not copied into the record), or `protocol default` when no source knows the model (then `prompt_cache_breakpoints` is left out and the protocol's own default applies).

**A run takes the markers from this record**, not from the data file. The compiled spec is what ran: a newer data file, installed after you compiled, changes nothing for that spec. A `prompt_cache_breakpoints` value on the row itself still wins. The record is never sent to a provider, and `prompt_cache_breakpoints` is not a wire field for any protocol (each protocol places its own markers from it).

A lab run also writes the records into its `run.json` as `model_data`, per agent and model row, so a run folder says which data the run used. They are left out of the run hash: caching changes cost and latency, never an answer, so a refreshed data file does not drop the cached traces.

A row with `model: any` has no record until a model is chosen; a compile that names the model gets it.

Other pointers (not in-process libraries):

| Source | URL | Reuse |
|--------|-----|--------|
| OpenRouter models API | https://openrouter.ai/api/v1/models | live HTTP (`supported_parameters`) |
| models.dev | https://models.dev | third-party sync source (`reusable: true`; MIT `api.json`; notice in `NOTICE`) |
| Hugging Face model cards | https://huggingface.co/models | cards / TGI |
| vLLM OpenAI server | https://docs.vllm.ai/en/latest/serving/openai_compatible_server.html | `think` / `chat_template_kwargs` |
| Ollama API | https://github.com/ollama/ollama/blob/main/docs/api.md | `think` |
| Aider `MODEL_SETTINGS` | https://github.com/Aider-AI/aider/blob/main/aider/resources/model-settings.yml | Aider-specific YAML |
| Continue.dev | https://github.com/continuedev/continue | product configs |

## How the catalog is applied

- **Infra aliases.** An infra names a model by an alias of its own (`gemma-worker`). Its `models.served` row says which catalog model it is, and the run adds that alias to the catalog (`ModelCatalog.add_alias`), so the window, pricing and settings of the real model apply to the alias. A name the catalog already knows keeps its own entry. See [Served models](infra.md#served-models).
- **Lookup.** `ModelCatalog.get(name)` matches the model key, then an alias, then an alias equal to the last `/` segment of `name`. Do not name a model or alias `default`: it collides with that last-segment lookup and with the infra `models.mappings.default` convention.
- **Modalities.** `ModelCatalog.accepts_modality(model, modality, direction="input")` is True for an unknown model, True for a known model with no `modalities` field, and otherwise `modality in` that list. Values are `text`, `image`, `audio`, `video`, `pdf`.
- **Defaults.** When the spec omits a setting, the runtime uses the catalog `defaults` value. Examples: `reasoning.effort`, `reasoning.budget_tokens`, `think`, `reasoning.mode`, `temperature`.
- **Clamping.** The runtime clamps numeric spec values to a setting's `min` and `max`. `enum` documents the accepted values but is not enforced.
- **Gating.** On a known model, these reasoning knobs are **deny-by-default**: `reasoning.effort`, `reasoning.mode`, `reasoning.exclude`, `reasoning.budget_tokens`, `think`, and `include`. The runtime does not send a knob that the entry does not list. Other settings are allowed unless marked `supported: false`.
- **Sampling and cache markers.** A model that rejects `temperature`, `top_p` or `top_k` lists it as `supported: false`, and the Anthropic and Bedrock layers then leave it off the wire. `prompt_cache_breakpoints` and `prompt_cache_retention` use the same marker; see [LLM prompt cache](llm-prompt-cache.md).
- **Limits.** `max_output_tokens` is an output ceiling. The lower of it and infra `generation.max_output_tokens` applies. `context_window` sizes the history when neither the agent nor infra sets one. Unknown models fall back to `128000` with a warning.
- **Unknown models.** The runtime sends the spec as written, and the catalog filters nothing.

## Full shape

```yaml
apiVersion: mas/v1
kind: LlmModelCatalog
metadata:
  name: standard
  version: "2026.9.2"
spec:
  sources:
    - id: litellm
      url: https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json
      reusable: true
  models:
    gpt-5:
      aliases: [openai/gpt-5]
      context_window: 400000
      max_output_tokens: 128000
      apis: [chat_completions, responses]
      modalities:
        input: [text, image]
        output: [text]
      defaults:
        reasoning.effort: medium
      settings:
        reasoning.effort: {enum: [none, minimal, low, medium, high, xhigh]}
        reasoning.mode: {enum: [standard, pro]}
        think: {supported: false}
```

| Model field | Meaning |
|-------------|---------|
| `aliases` | Other names that resolve to this entry (`openai/gpt-5`) |
| `context_window` | Input window in tokens |
| `max_output_tokens` | Output-token ceiling |
| `max_thinking_tokens` | Largest thinking budget the model accepts (informational) |
| `thinking_mode` | How the model thinks. The Anthropic, Bedrock and Gemini layers read it to build the thinking request: `none`, `budget` (the caller sets a token budget), `level` (a discrete low/high level), `adaptive` (the model decides, the caller sets an effort), `always_on` (always thinks, not switchable) |
| `apis` | Wire APIs the model is served on: `chat_completions`, `responses`, `ollama`, `vllm`, `anthropic`, `gemini` |
| `modalities` | Optional `input` / `output` lists (`text`, `image`, `audio`, `video`, `pdf`). Omitted means unknown: the catalog does not filter |
| `defaults` | Values used when the spec omits a setting. `think.chat_template_kwargs: true` sends `think` as `chat_template_kwargs.enable_thinking` (vLLM chat templates) |
| `settings.<name>` | `supported` (default `true`), `min`, `max`, `default`, `enum` |
| `pricing` | USD per million tokens (`input_per_million_tokens`, `cached_input_per_million_tokens`, `output_per_million_tokens`) used for cost estimates |

`sources[]` entries take `id` (required), `title`, `url`, `note`, and `reusable` (default `false`).
Bump `metadata.version` when curated numbers change.

## See also

- [LLM reasoning / thinking](llm-reasoning.md)
- [LLM prompt cache](llm-prompt-cache.md)
- [LLM providers](llm-providers.md)
- [agent.md: Output-token limits](agent.md#output-token-limits)
- [Summarization](summarization.md): context-window sizing
- [Infra manifests](infra.md): per-deployment overrides
