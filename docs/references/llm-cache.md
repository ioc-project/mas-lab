<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# LLM cache reference

**Packages:** `runtime/` (pipeline, cache file format), `ctl/` (ref merge, engine wiring), `library-standard/` (`LlmCacheMiddleware` plugin, `type: layer`) · **Schema:** [`infra-llm-cache-params.schema.yaml`](../schemas/runtime/fragments/infra-llm-cache-params.schema.yaml) · **Middleware id:** `llm_cache`

This page is the full reference for the `llm_cache` infra middleware. It stores model responses on disk, so a repeated request skips the LLM call. Read it to record a run, replay it offline, or share a cache across a deployment. For a walkthrough, see the [hands-on guide](../manifests/llm-cache.md).

Terms: *infra* is the layer that says where things are and how to reach them. *Middleware* is a step that wraps the LLM call. A *run* is one execution of an agent or MAS. This page is the LLM response cache (`llm_cache`). The *trace cache* stores whole-run traces and is a different store.

## The problem

LLM calls cost money and vary between runs. The cache stores each response under a key built from the request. A later run reads the stored response instead of calling the model.

Read, write, and replay are separate switches on `kind: InfraMiddleware` manifests. To record once and replay offline:

1. Record: set `allow_read: false` and `allow_write: true`.
2. Replay: set `allow_read: true`, `allow_write: false`, and `raise_on_miss: true`. Any request the cache lacks then fails.

The [manifest example](#inframiddleware-manifest) below shows the YAML.

One middleware manifest can serve recording and replay. Override
`infra:spec.pipeline[layer=llm_cache].params.allow_read`,
`allow_write`, and `raise_on_miss` with typed YAML booleans for a run.
For a standalone file, `mas-ctl compile infra/llm-cache.yaml --override
'infra:spec.params.allow_write=true'` emits a modified document without
rewriting the original. See the [override reference](../cli/overrides.md#syntax)
for complete commands and environment-variable usage.

---

## One cache

The `llm_cache` infra middleware is the only LLM response cache. Nothing else in the engine stores responses.

| Way to turn it on | Effect |
| --- | --- |
| `InfraMiddleware` with `layer: llm_cache` | You write the step and its `params`. |
| `--cache-read` / `--cache-write` / `--cache-read-only` on `mas-ctl chat`, `MAS_LLM_CACHE_READ` / `MAS_LLM_CACHE_WRITE`, `RuntimeEngine.spec.cache.read` / `write` | `build_engine` inserts an `llm_cache` step when the infra has none. |

When the infra already has an `llm_cache` step, the CLI flags overlay its `allow_read` / `allow_write`. The environment variables and `RuntimeEngine` flags leave it as written. `RuntimeEngine` `cache.enabled: false` turns both off. Default: off.

Source: `ctl/src/mas/ctl/session/engine_factory.py`.

---

## Pipeline model

### Invoke path

```text
LLM_CALL (forward):

  ┌──────────────┐     ┌────────────────────┐     ┌──────────┐     ┌──────────────┐
  │ LiveLlmEngine│  →  │ LlmCacheMiddleware │  →  │ router   │  →  │ leaf pipeline│
  │ (public)     │     │ (common step)      │     │          │     │ + provider   │
  └──────────────┘     └────────────────────┘     └──────────┘     └──────────────┘
         ▲ miss + allow_write
         │ SHA-256(exchange_preview) → cache_path JSON
         ▼ hit + allow_read
       return MODEL_TEXT (router and leaf pipeline never called)
```

`LlmCacheMiddleware.invoke`:

1. Pass through to `inner` when `not (allow_read or allow_write)` or `io.op != "LLM_CALL"`.
2. Call `exchange_preview("LLM_CALL")` **once**. It has side effects on correlation state.
3. On a hit (`allow_read` and key in cache), return the cached `EngineIoReturn`. It is text, `TOOL_CALL`, or `PARALLEL_TOOL_CALLS`, as recorded. It is tagged `cache_status: hit`, `cache_layer: infra_llm_cache`.
4. On a miss with `allow_read and raise_on_miss`:
    - append `{key, preview}` to `miss_log_path` when set,
    - record a `cache.lookup` miss,
    - raise `RuntimeError`.
5. Otherwise await `inner.ainvoke(io)`. On `allow_write` and `MODEL_TEXT` with `next_step` in `{STOP, TOOL_CALL, PARALLEL_TOOL_CALLS}`, persist the response.

Source: `library-standard/src/mas/library/standard/plugins/infra/llm_cache.py`. The runtime dispatches by registry name from `runtime/src/mas/runtime/layers/pipeline.py`.

### What is cached

| `LLM_CALL` outcome | `next_step` | Written when `allow_write`? | Replayed when `allow_read`? |
| --- | --- | --- | --- |
| Final text answer | `STOP` | Yes | Yes |
| Single tool request | `TOOL_CALL` | Yes | Yes |
| Parallel tool batch | `PARALLEL_TOOL_CALLS` | Yes | Yes |

The cache stores only **`LLM_CALL`** responses. It does not cache `TOOL_CALL` or `TOOL_RESULT` engine ops. Tool *outputs* still change the preview, and so the key, of later `LLM_CALL` entries.

### Cache key

- **Key:** `sha256("leaf={name}\\nmodel={canonical}\\napi_base={url}\\n" + exchange_preview)`. The preview is the conversation assembled so far, including the user query and prior tool results. The route prefix keeps a shared cache file from replaying one leaf's answer for another model or host. The endpoint is part of the key on purpose: the same model name on two hosts can answer differently. A cache written by this key will not hit after the leaf's `api_base` changes. `trace_cache_portable` covers the lab's trace cache, not this middleware key.
- **Lookup:** try that routed key first. If it misses and only one leaf is configured, try the older preview-only hash (`sha256(preview)`) so entries written before routing still hit. If more than one leaf is configured, ignore the old key (it has no leaf, so it could cross hosts). Writes always use the routed key. There is no version field in the file.
- **Value:** a plain string (simple `STOP` text) or a structured dict (tool calls, parallel tools, optional `_preview` annotation).
- **File:** a single JSON object at `cache_path`.
- Each agentic turn has one key. Post-tool completions are separate entries.
- Non-deterministic tool-call IDs change the preview between runs.

### Deterministic trajectory replay

When **tools are deterministic** (same inputs give the same tool results), replay reproduces the recorded trajectory. Every turn is a cache hit. The provider is never called.

Requirements for strict offline replay (`raise_on_miss: true`):

1. Same `cache_path` and replay manifest as the recording.
2. Same overlays, tools, and prompts as the recording run.
3. Stable tool-call IDs in the preview (live recordings) or deterministic tools.

### Ref merge order

Infra refs merge in this order (`merge_infra_refs`):

```text
workspace infra_refs
  → user default_infra (if no workspace infra)
  → CLI --infra-ref flags (left to right)
```

Each ref's `pipeline` steps append via `_merge_pipeline(a, b) → a + b`.

### Pipeline wrap order

Only **`InfraMiddleware`** refs (and explicit bundle pipeline entries) append to `llm_proxy.pipeline`. **`LLMProxy`** and **`LLMLocal`** refs supply provider config only (`api_base`, `model_access`, …). They add no pipeline steps.

`LiveLlmEngine.install_infra_pipeline` wraps `per: all` steps (cache) on
that engine. Destination steps raise if passed there; `build_engine`
splits first. Remaining steps run in front of each routed provider:

```text
merged: [ llm_cache, fault_inject ]

engine steps:  LiveLlmEngine → llm_cache → assemble
leaf steps:    router → fault_inject → provider

invoke: LiveLlmEngine → llm_cache → assemble → router → fault_inject → provider
```

**First shared `llm_cache` entry is the common outermost middleware.**
Non-cache steps keep merge order in front of each leaf.

| Scenario | CLI order effect |
| --- | --- |
| One provider + one `llm_cache` ref | Order is irrelevant. Only the middleware adds a step. |
| Multiple middleware refs | The first merged ref is outermost. List `llm_cache` before the others. |
| `InfraBundle` `spec.entries[]` | Entry order defines merge order. In `standard:llm-proxy-cached`, the cache comes before openai. |

Sources: `ctl/src/mas/ctl/workspace/config.py`, `ctl/src/mas/ctl/infra/resolve.py`,
`runtime/src/mas/runtime/layers/pipeline.py`.

### `cache_path` hydration

At resolve time (`resolve_infra_refs`), `mas-ctl` fills a missing or empty `params.cache_path` for each `llm_cache` pipeline entry:

```text
$XDG_CACHE_HOME/mas/llm_cache.json
```

The path is `UserConfig.cache_dir / "llm_cache.json"`. An explicit `cache_path` in the manifest is never overwritten.

At infra load time, relative `cache_path` and `path` strings become absolute paths. They resolve against the directory that contains the middleware YAML file. Infra file refs themselves resolve from the MAS or agent **anchor**, or from the workspace root. They never resolve from the process working directory. See [infra.md](../manifests/infra.md).

The stable way to choose the path is `cache_path` on the LLMProxy row (or on the `llm_cache` step you wrote). `MAS_LLM_CACHE` is a last-minute fallback: the command line reads it once, and it sets the path for the step that `build_engine` inserts for the flags above when the row has no `cache_path`. It does not change the `cache_path` of a step you wrote in the infra. In the same way `MAS_LLM_CACHE_READ` / `MAS_LLM_CACHE_WRITE` apply when `spec.cache.read` / `write` of the `RuntimeEngine` is not set. The order is: command-line flag, spec, environment setting, default.

---

## `InfraMiddleware` manifest

```yaml
apiVersion: infra/v1
kind: InfraMiddleware

metadata:
  name: llm-cache-write

spec:
  layer: llm_cache               # required; selects LlmCacheMiddleware
  for: llm                       # default
  params:
    allow_read: false
    allow_write: true
    raise_on_miss: false
    include_preview: false
    cache_path: .cache/run.llm-cache.json
```

`_load_file` loads the manifest when `kind: InfraMiddleware`. `spec.layer` becomes the pipeline entry `layer` id. `spec.params` becomes the `params` dict.

Schema: `docs/schemas/runtime/fragments/infra-llm-cache-params.schema.yaml`.

---

## Parameters (`spec.params`)

| Param | Type | Default | Meaning |
| --- | --- | --- | --- |
| `allow_read` | boolean | `true` | Look up `cache_path` before calling the provider |
| `allow_write` | boolean | `true` | Persist `LLM_CALL` responses (`STOP`, `TOOL_CALL`, `PARALLEL_TOOL_CALLS`) |
| `raise_on_miss` | boolean | `false` | When `allow_read` is set and the key is missing, raise instead of calling the provider |
| `include_preview` | boolean | `false` | On write, store `_preview` (conversation text incl. user query) per entry |
| `cache_path` | string \| null | XDG default* | JSON file path |
| `path` | string | none | Alias for `cache_path`. Hydration only checks `cache_path`, so set `cache_path` explicitly |
| `write_mode` | `append` \| `replace` | `append` | `replace` truncates `cache_path` once per process at startup (fresh recording); `append` merges new keys into the existing file |
| `miss_log_path` | string \| null | none | On a `raise_on_miss` miss, append `{key, preview}` as one JSON line, to diff record vs replay |
| `replay_delay_min_s` / `replay_delay_max_s` | number ≥ 0 | `0` / `0` | Sleep a uniform random delay in this range on each hit, to restore live-like pacing |
| `enabled` | boolean | `true` | Legacy: `false` disables both read and write when `allow_read` / `allow_write` are omitted |

\* Hydrated at resolve when null or omitted. See [cache_path hydration](#cache_path-hydration).

`apply_middleware` calls `LlmCacheMiddleware.wrap`, which resolves the switches like this:

```python
enabled = params.get("enabled")
default_on = True if enabled is None else enabled is not False
allow_read = params.get("allow_read", default_on) is not False
allow_write = params.get("allow_write", default_on) is not False
raise_on_miss = params.get("raise_on_miss", False) is True
include_preview = params.get("include_preview", False) is True
```

The same schema also carries the fault-injection middleware knobs (`rate`, `failure_rate`, `status_codes`, `errors`, `message`). They do not apply to `llm_cache`.

### Cache entry format

Keys are SHA-256 hex strings. Values are either:

**Plain string** (backward compatible): the final text answer. A new entry is a dict that also holds `model`; a plain string still loads.

```json
{ "a1b2c3…": "Hello, world." }
```

**Structured dict**: a tool-call or annotated entry.

```json
{
  "d4e5f6…": {
    "next_step": "TOOL_CALL",
    "tool_name": "lookup",
    "tool_arguments": {"q": "POTUS"},
    "model": "gpt-4o",
    "text": "",
    "finish_reason": "tool_calls",
    "_preview": "[user]\n  Who is POTUS?"
  }
}
```

`_preview` is present only when the write manifest sets `include_preview: true`. Reads ignore it. Use it to identify entries when you prune by hand.

---

## Mode recipes

| Goal | `allow_read` | `allow_write` | `raise_on_miss` |
| --- | --- | --- | --- |
| Normal read-through cache | `true` | `true` | `false` |
| Record run (always hit provider) | `false` | `true` | `false` |
| Replay run (strict, no provider on miss) | `true` | `false` | `true` |
| Warm cache (no stale reads) | `false` | `true` | `false` |
| Read-only CI (never write) | `true` | `false` | `false` |

---

## `cache_path` locations

| Approach | Example | Notes |
| --- | --- | --- |
| Next to infra YAML | `.cache/tutorial.llm-cache.json` | Resolved relative to the middleware manifest directory |
| Repo example | `cache/demo.llm-cache.json` in infra YAML | Resolves to `library-samples/infra/cache/demo.llm-cache.json` |
| XDG default | `null` or omit | `standard:llm-cache-*` refs |
| Env `MAS_LLM_CACHE` | n/a | Fallback when the row has no `cache_path`, only for a step inserted by the cache flags |

Delete the JSON file to invalidate all entries, or use `write_mode: replace` on the recording manifest. The format is `{ "<sha256-hex>": "<text>" | {…}, ... }`. See [Cache entry format](#cache-entry-format).

---

## Bundled and example manifests

| Ref / path | `allow_read` | `allow_write` | `raise_on_miss` | `cache_path` |
| --- | --- | --- | --- | --- |
| `standard:llm-cache` | `true` | `true` | `false` | XDG |
| `standard:llm-proxy-cached` | (bundle) | n/a | n/a | cache + `standard:openai` |
| `library-samples/infra/llm-cache-write.yaml` | `false` | `true` | `false` | `cache/demo.llm-cache.json` (under infra dir) |
| `library-samples/infra/llm-cache-replay.yaml` | `true` | `false` | `true` | same |

---

## Known limitations

| Gap | Status | Workaround |
| --- | --- | --- |
| Stop caching mid-run / mid-experiment | Not implemented | Use write manifest only on record runs; replay manifest on CI runs |
| Prune or invalidate single entries | Not implemented | Delete `cache_path` or edit the JSON manually; use `include_preview: true` to find keys |
| Human-readable query in cache file | Opt-in | `include_preview: true` stores `_preview` (includes user message) per entry |
| Cache file written before the single `llm_cache` step | May not hit | Record again. The key scheme changed when the provider wrap was removed |
| Non-deterministic tool-call IDs | Runtime behaviour | Record with a live provider or deterministic tools for strict replay |

`raise_on_miss: true` is the safeguard for **fully offline** replay. Any cache miss is a hard error, so CI never silently calls a live provider.

---

## Implementation index

| Component | Path |
| --- | --- |
| Middleware | `library-standard/src/mas/library/standard/plugins/infra/llm_cache.py` (`LlmCacheMiddleware`) |
| Pipeline | `runtime/src/mas/runtime/layers/pipeline.py` (`apply_middleware`, `wrap_call_stack`) |
| Serialize / deserialize | `library-standard/src/mas/library/standard/lib/llm/cache.py` (`middleware_cache_serialize`, `middleware_cache_deserialize`) |
| Tests | `runtime/tests/test_middleware_llm_cache.py`, `runtime/tests/test_infra_pipeline_bidirectional.py` |
| Ref merge | `ctl/src/mas/ctl/infra/resolve.py` (`resolve_infra_refs`, `_merge_pipeline`, `_hydrate_pipeline_cache_paths`) |
| Ref ordering | `ctl/src/mas/ctl/workspace/config.py` (`merge_infra_refs`) |
| Engine wiring | `ctl/src/mas/ctl/session/engine_factory.py` (`build_engine`, `LiveLlmEngine.install_infra_pipeline`) |
| Session resolve | `ctl/src/mas/ctl/session/infra_resolve.py` (`resolve_session_infra`) |
| Schema | `docs/schemas/runtime/fragments/infra-llm-cache-params.schema.yaml` |
| Bundled YAML | `library-standard/src/mas/library/standard/libs/standard/llm-cache.yaml`, `llm-proxy-cached.yaml`, `library-samples/infra/llm-cache-*.yaml` |

## Seed a cache from earlier runs

`mas-lab cache llm import RESULTS_DIR --cache-path llm_cache.json` builds the cache file from the traces of runs that already happened. Example: a campaign ran without a cache; import its traces, then replay it with `raise_on_miss: true` and no model is called. Only calls of completed runs that did not fail are imported. The key is built from the recorded request (model, messages, offered tools) by the same functions as a live call, so an entry is hit exactly when the live call would be. A provider's reasoning state is not in a trace and is not restored. Each new entry stores the model it was recorded for (`model`, the canonical id of the key), so `mas-lab cache list` counts entries per model and `mas-lab cache clear --name gpt-4o` empties one model. An entry written before the field exists is named `llm`; it still loads and replays.

---

## See also

- [llm-cache.md](../manifests/llm-cache.md): getting started and walkthrough.
- [infra.md](../manifests/infra.md): infra kinds and bundles.
- [execution.md](../manifests/execution.md): RuntimeEngine cache flags.
- [user-config.md](../user-config.md): XDG paths.
- [Context management](context-management.md): cache stability and cost.
