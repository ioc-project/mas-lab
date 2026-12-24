<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Infrastructure manifests (`apiVersion: infra/v1`)

**Package:** `ctl/` | **Model:** `mas.ctl.infra.models.InfraManifest` | **Resolver:** `mas.ctl.infra.resolve.resolve_infra_refs`

An **infra** manifest declares *where* deployment resources live.
It covers LLM endpoints (proxy URL, API-key SecretRef, model mappings), tool servers, application and A2A agent endpoints, and middleware wrapped around LLM calls.
Write one when you point a MAS at a different provider, proxy, tool server, or cache without editing any agent.

Terms used on this page:

- **Infra bundle** (`kind: InfraBundle`): one reference that composes several infra files.
- **LLM proxy** (`kind: LLMProxy`): an OpenAI-compatible HTTP endpoint that serves models.
- **Tool server**: a process that serves tools to agents, usually over MCP (Model Context Protocol, a standard for serving tools over a connection).
- **A2A** (Agent2Agent): a protocol for calling agents that run elsewhere.

```yaml
apiVersion: infra/v1
kind: LLMProxy
metadata:
  name: openai-direct
spec:
  protocol: openai
  proxy:
    api_base: https://api.openai.com/v1
    api_key: {secret: openai}
```

`protocol: anthropic`, `gemini`, `azure`, `bedrock`, `vertex`, `openresponses`, `groq`, `openrouter`, `xai`, `litellm`, `cerebras`, `mistral`, `vllm`, `huggingface`, and `databricks` are the same sugar as `openai`: a url becomes layers `[http, <protocol>]`.

```yaml
apiVersion: infra/v1
kind: LLMProxy
metadata:
  name: anthropic-direct
spec:
  protocol: anthropic
  proxy:
    api_base: https://api.anthropic.com/v1
    api_key: {secret: anthropic}
```

Groq, OpenRouter, xAI, LiteLLM, Cerebras, Mistral, vLLM, and Hugging Face inherit the openai body. Databricks posts that body at `/serving-endpoints/{name}/invocations`. Azure, Bedrock, and Vertex have their own POST. Bundled rows: `standard:groq`, `standard:openrouter`, `standard:xai`, `standard:litellm`, `standard:cerebras`, `standard:mistral`, `standard:vllm`, `standard:huggingface`, `standard:databricks`, `standard:azure`, `standard:bedrock`, `standard:vertex`, `standard:openresponses`.

Write `api_base` as a plain host URL. Write `api_key` as `{secret: NAME}`. Values live in the secret store (`mas-ctl secrets set`). If `proxy.api_base` is empty, `mas-ctl` falls back to `OPENAI_BASE_URL`, then `OPENAI_API_BASE`. A file that already sets `api_base` wins over those variables.

The runtime resolves infra from deployment configuration, in this order of source:

- workspace `config.yaml` `infra_refs`
- the `MAS_INFRA_REFS` env var
- the user `default_infra`
- CLI `--infra-ref`

`infra_refs` is not a field on Agent, MAS, or Overlay manifests.

Terms are in the [glossary](../glossary.md).
Back to the [manifest hub](README.md).
Schema: [`infra.schema.yaml`](../schemas/runtime/infra.schema.yaml).
Remote tools: [ToolServerRegistry](../references/tool-server-registry.md).

## Contents

- [Ref merge order](#ref-merge-order)
- [Several LLMProxy refs](#several-llmproxy-refs)
- [Kinds](#kinds)
- [LLMProxy models](#llmproxy-models)
- [Bundles](#bundles)
- [Relative refs and anchor](#relative-refs-and-anchor)
- [A2A agent endpoints](#a2a-agent-endpoints)
- [Rows a Flavour binds](#rows-a-flavour-binds)
- [Separation from Flavour](#separation-from-flavour)
- [LLM cache middleware](#llm-cache-middleware)
- [LLM scheduler middleware](#llm-scheduler-middleware)
- [Tool cache, tool scheduler and tool loop guard](#tool-cache-tool-scheduler-and-tool-loop-guard)
- [Fault-injection middleware](#fault-injection-middleware)
- [CLI overrides](#cli-overrides)
- [LLM output-token policy](#llm-output-token-policy)
- [Local tool source](#local-tool-source)
- [ToolServerRegistry](#toolserverregistry)

## Ref merge order

Refs merge left to right:

1. Workspace `infra_refs`. The `MAS_INFRA_REFS` env var replaces this list when set.
2. The user `default_infra`, only when the workspace lists no refs.
3. The `infra:` block of `config.yaml`, if any: the same properties as `spec` of a bundle, written inline (see below). It wins over the files of step 1.
4. Each CLI `--infra-ref`. It replaces steps 1 and 2; the inline block of step 3 still applies, under it.

The merge drops duplicates.

The same rows can be written inline in `config.yaml`, with no file, and changed from the command line:

```yaml
# config.yaml
infra:
  stores:
    neo4j: {uri: "bolt://localhost:7687", user: neo4j, password: {secret: neo4j-password}}
```

`--override workspace:infra.stores.neo4j.uri=bolt://other:7687` changes one value for one run. `includes`, `entries`, `proxy`, `server` and `runtime_engine` are not accepted inline; use `infra_refs`, `providers` and `runtime:`.
When nothing is configured, the runtime uses `standard:production` (direct OpenAI).
`standard:local-tools` is always merged first (see [Local tool source](#local-tool-source)).

Middleware, tool servers, and endpoints merge as follows:

- `tool_servers` merge by `id`.
- `endpoints` merge by name.
- Middleware steps append in order.
- `models.generation` on an `LLMProxy` that omits `proxy.api_base` overlays output-token policy onto the resolved view.

Each `LLMProxy` / `LLMLocal` that declares `proxy.api_base` is a **leaf**, not a last-wins overlay of `api_base` / `api_key`. See [Several LLMProxy refs](#several-llmproxy-refs).

## Several LLMProxy refs

List as many provider manifests as you need, the same way you list tool servers.
The agent (and eval) names a **model** — optionally an alias in `models.mappings`.
A routing layer picks the leaf whose `models.allowed` (and mapping keys) claim that name, matching tool-name routing and A2A endpoint names.

```yaml
# workspace config.yaml
infra_refs:
  - standard:openai          # allowed: gpt-4o, gpt-4o-mini, …
  - ./infra/judge-proxy.yaml # allowed: [judge-special]
```

```yaml
experiment:
  models:
    main: gpt-4o-mini
    judge: judge-special     # eval_mce uses the judge-proxy leaf
```

An empty `models.allowed` is the default (`*`) owner, like a local tool provider. Two stars, or two leaves claiming the same name, is an error.
Two files with the same `metadata.name` do not error: the later ref **replaces** the earlier leaf, including `api_base`, `api_key`, `models.allowed`, mappings, and that leaf's steps.
Pinning a call to a leaf by infra name is not in this release.

Each leaf owns its credentials. The engine does not forward the first leaf's `api_key`; the layer reveals that leaf's secret at the request. `mas-ctl` checks every live leaf at engine build, including a leaf the run never calls. A named model that no leaf claims is an error.

The middleware cache key includes the leaf name, canonical model, and `api_base`. A cache written for one endpoint does not hit on another. See [Cache key](../references/llm-cache.md#cache-key).

A **model router** (LiteLLM, an internal gateway) is still one `LLMProxy` whose `api_base` is the router URL. Put it in `infra_refs` like any other leaf.

An `LLMProxy` that only sets `models.generation` (no `api_base`) remains a policy overlay, not a second connection.

### Pipeline vs several leaves

The engine runs the pipeline. Callers always hold `LiveLlmEngine`. Each middleware plugin declares `for` (`llm` or `tool`) and `per` (`all` = one shared copy, `destination` = one copy per LLM leaf or tool server). Cache sets `for: llm` and `per: all`; scheduler and fault injection set `for: llm` and `per: destination`. A step with no `for` wraps `llm` only. `PipedLLMProvider` is the LLM leaf call; `PipedToolCall` is the tool-server wrap.

```text
LLM_CALL
  LiveLlmEngine
    → llm_cache          (common step on this engine)
      → assemble
        → shared layers that react to a failure (per: all: retry, breaker, fallback)
          → route stage    (model name → routes → LLMProxy leaf; the model router orders them)
            → that leaf's pipeline   (llm_scheduler, fault_inject, typed entry.pipeline)
              → that leaf's provider

TOOL_CALL
  LiveLlmEngine
    → per: all tool steps
      → PipedToolCall for the server that claims this tool (destination steps)
        → execute_engine_tool
```

A `tools: "*"` (or omitted / empty-string `tools`) destination wraps every name no other server lists, except runtime system tools (`request_human_input`, `inform_user`, `create_subagent`). Those stay on the local dispatch unless a server lists them. After the tool-provider registry has initialized, the dest router sees that star server's advertised names and wraps only those; leftover unknown names stay on the raw dispatch.

How steps land there:

| Source | Where it runs |
| --- | --- |
| `InfraMiddleware` / workspace `middleware` with `layer: llm_cache` | Common step on the engine |
| Other `InfraMiddleware` refs (scheduler, fault inject, …) | Cloned in front of **each** leaf |
| `LLMProxy.spec.pipeline` | That leaf only, except `llm_cache` (`per: all`), which is lifted to the shared wrap and applies to every connection |
| Typed bundle `entries[].pipeline` on an `llm_provider` slot | That leaf only |

`standard:llm-proxy-paced` is `[llm_cache, llm_scheduler, openai]`: the cache is common; the scheduler wraps the OpenAI leaf. Two LLMProxy refs plus that bundle clone the scheduler in front of each connection.

## Kinds

| `kind` | Purpose | Main `spec` fields |
| -------- | --------- | --------- |
| `InfraBundle` | Compose other infra files; recursive merge | `entries[]` (typed slots) or `includes[]` + `pipeline[]` |
| `InfraMiddleware` | Pipeline middleware (`llm_cache`, `fault_inject`) wrapped around LLM or tool calls | `layer`, `for`, `per`, `params` |
| `LLMProxy` | LLM endpoint (`protocol: openai` / `anthropic` / `gemini` / `azure` / `bedrock` / `vertex` / `openresponses` / `groq` / …), model allow-list, mappings, defaults | `protocol`, `proxy`, `models` |
| `LLMLocal` | Local inference (e.g. Ollama); `server` and `models.available` are aliases of `proxy` / `models.allowed` | `server`, `models` |
| `ToolServerRegistry` | MCP endpoint to consume or deploy, or local tool/skill paths (`protocol: local`) | `tool_servers[]` |
| `ArtifactLibraryRegistry` | Remote skill and prompt libraries (GitHub, static HTTP index, later MCP) | `libraries[]` |
| `Application` | Named service and A2A agent endpoints | `endpoints` |
| `Datastore` | Named data-store connections (Neo4j, ClickHouse, OpenTelemetry, any other name). See [Datastores](#datastores) | `stores` |
| `ServiceBundle` | Processes or compose stacks started by `service_start` / `service_stop` | `services` |
| `ToolRegistry` | Logical tool-set id → JSON tool index path | `tools[]` |
| `ToolProvider` | Semantic tool name → in-process implementation | `tools{}` |
| `PersonalSecrets` | Logical token id → env var name (keep the file gitignored) | `token_refs[]` |
| `SecretsProvider` | Secrets backend id and parameters | `provider`, `params` |
| `RuntimeEngine` | Kernel/engine tuning; **rejected in `infra_refs`**, use `runtime_refs` ([runtime-engine.md](runtime-engine.md)) | `engine`, `cache`, `stream`, `parallel` |
| `Stack` | Named layers a Flavour `bind.llm` / `bind.tools` (or `bind.agents.<id>.llm` / `.tools`) can pick (`{stack: NAME}`), bottom first | `layers[]` |
| `Identity` | Named identity records: a scheme and its params. A layer of the `identity` kind names a record. See [Identity](#identity) | `identities[]` |
| `Sandbox` | Where an agent's tool bodies run and what they may touch: an `execute_sandbox` plugin, its root and options, or a policy file in a standard format. A Flavour's `bind.sandbox` links agents to it. See [Choose or write a sandbox](sandbox.md) | `plugin`, `root`, `params`, `policy` |
| `Memory` | Where a memory lives, named once so several Flavours share it: an address (`sqlite:` or a scheme a memory plugin serves), a secret reference and the backend's own settings. A Flavour's `bind.memory.<name>: {row: NAME}` links a memory to it. See [Memory](../design/memory.md) | `url`, `secret`, backend settings |
| `Authorization` | Named policies: who may call, apart from who they are. A chain row names one with `authorize`. See [Authorization](../references/authorization.md) | `policies[]` |
| `LifecycleHook` | `lifecycle_hook` plugins `mas-ctl` calls when an exposure or a run opens or closes, each with its `params`. See [Lifecycle hooks](../references/lifecycle-hooks.md) | `hooks[]` |

### Datastores

A `Datastore` row names the stores a lab step or exporter talks to. The spec is the stable configuration; a CLI
flag or an environment variable is only a last-minute override. Precedence: CLI, then spec, then default.

```yaml
apiVersion: infra/v1
kind: Datastore
metadata: {name: stores}
spec:
  stores:
    neo4j:
      uri: bolt://localhost:7687
      user: neo4j
      database: neo4j
      password: {secret: neo4j}
    otel:
      endpoint: http://localhost:4318
      protocol: http
      service_name: my-lab
```

Well-known names: `neo4j` (`uri`, `user`, `database`, `password`), `clickhouse` (`host`, `port`, `user`, `database`,
`uri`, `table`, `password`) and `otel` (`endpoint`, `protocol`, `service_name`, `app_name`). Any other name is a free
mapping. A `password` must be a SecretRef, a `uri` or `endpoint` must not hold credentials, and a `port` is an
integer. When two files name the same store, the later one replaces the earlier one.

### Service bundles

A `ServiceBundle` names the processes and compose stacks a pipeline needs (`service_start` / `service_stop`, or a
`kind: service` fixture of the environment). Each entry under `services`:

| Key | Meaning |
| --- | --- |
| `backend` | `process` (default for a `command`), `docker-compose` (a `compose_file` next to the bundle), or `catalogue`. Any other name is a service provider registered under `type: service` |
| `command` | The process to run (a list, or a string split like a shell line) |
| `env` | Variables of the service. A plain value is also exported to the run (`{output_dir}` is filled in); a `{secret: NAME}` reaches the service's own process only |
| `health_check` | `url` and `timeout`: what `service_start` waits for (`health_timeout` of the step overrides the timeout) |
| `triggers.observability_backends`, `auto_start` | Start the service with a run whose flavour uses one of these backends |
| `required` | `true`: a start that fails, or a health wait that times out, raises. The default only logs a warning and the pipeline goes on |

`slim-node` (from `library-ioa`, `pip install 'mas-lab-library-ioa[slim]'`) starts a SLIM node as a process and waits
until its port accepts a connection (the address is the `--listen` of its `command`; a service with no command is refused):

```yaml
services:
  node:
    backend: slim-node
    command: [python, -m, library_ioa.plugins.slim.node, --listen, "127.0.0.1:46357"]
    health_check: {url: "tcp://127.0.0.1:46357", timeout: 15}   # TCP probe; the url only turns the wait on
```

A `protocol: slim` row of an `Application` then dials `http://127.0.0.1:46357`. A bundle cannot hand a started
service's port to a row; for a free port per run use a `kind: process` fixture with `port: auto` and
`${fixture.<name>.url}` ([environment.md](environment.md#in-infra-files)). See
[slim](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/slim/slim.md).

A process service runs in its own process group; its output goes to `fixture.log` under
`<output>/.environment/fixtures/.services/<name>/`, and its pidfile is `.../.services/<name>.json`. A compose
service is project `mas-lab-svc-<name>`, brought up with `docker compose up -d --wait`. The engine behind both is
described in [environment.md](environment.md).

### Identity

An `Identity` document holds **records**: an `id`, a `scheme` (an installed `identity_scheme` plugin) and its `params`. A
secret param is a `{secret: NAME}` reference; a value written in its place is refused, by the field name. An `identity`
layer names one record with `params.identity`, and the Flavour that binds the stack gives the layer the record's scheme
and params, the id of the agent whose stack it is on, and nothing else. The Agent and MAS manifests say nothing about
identity: `mas-ctl validate` refuses an `identity`, `identities`, `credential` or `credentials` key under their `spec`.

```yaml
apiVersion: infra/v1
kind: Identity
metadata: {name: fare-desk-identities}
spec:
  identities:
    - id: desk-badge
      scheme: signed_badge
      params: {key: {secret: desk-issuer-key}, subject: desk, claims: {group: infraadmin}}
```

Where the layer sits:

| Where | How |
| --- | --- |
| A tool server | The server row's `pipeline` lists an `identity` step that names the record; it sits between the `http` transport and `mcp`. |
| An LLM call | A `Stack` named by `bind.llm` or `bind.agents.<id>.llm`; `{agent}` in `params.identity` is the agent that rides it. |
| A call between agents | A row of the agent's `bind.agent_comm` chain with `protocol: identity`. |

`mas-ctl identity list | check | describe` read the records as a session would ([mas-ctl](../cli/mas-ctl.md#identity)).
A record whose secret cannot be read stops the start with one `identity.startup` event (`refused:missing_secret`) and no
value. See [Identity](../references/identity.md) and [Tutorial 16](../tutorials/16-identity/README.md).

### Authorization

An `Authorization` document holds **policies**: an `id`, a `provider` (an installed `authorizer` plugin) and its
`params`. The `identity` layer (a row of a chain or an `identity` step) names one with `authorize: <id>`;
the bind step refuses an id no row declares and lists the ids it knows. See
[Authorization](../references/authorization.md).

```yaml
apiVersion: infra/v1
kind: Authorization
metadata: {name: who-may-call}
spec:
  policies:
    - id: team
      provider: static
      params: {allow: [did:key:z6Mk...]}
```
### LifecycleHook

A `LifecycleHook` document lists `hooks`: an `id`, a `plugin` (an installed `lifecycle_hook` plugin), `params`,
`events` (optional: fewer events than the plugin supports), `on_error` (`log`, the default, or `fail`), `timeout_s`
(default 30, at most 300) and `enabled` (default `true`). A secret param is a `{secret: NAME}` reference. Hooks run in
the order listed and close in reverse. The Flavour's `bind.hooks` picks rows by id; without it every enabled row runs.
Nothing runs, and no hook code is loaded, when no row is listed. See [Lifecycle hooks](../references/lifecycle-hooks.md).

### Not used yet

The schema validates `ToolRegistry`, `ToolProvider`, `PersonalSecrets`, and `SecretsProvider` documents, and the resolver accepts them.
`mas-ctl` does not read their fields in this release.

### Typed bundle entries

`spec.entries[]` is the typed form of a bundle.
Each entry has these fields:

- `id`: the slot name.
- `type`: the leaf kind the slot expects. One of `llm_provider`, `llm_local`, `tool_provider`, `tool_registry`, `tool_server_registry`, `otel_collector`, `datastore`, `secrets_provider`, `application`, `infra_middleware`.
- `ref`: the leaf reference.
- `pipeline`: optional, a serial list of middleware steps. On an `llm_provider` / `llm_local` entry this wraps **that** leaf only. On an `infra_middleware` entry it stays in the shared merge (cache still hoists to the common wrap).

When `entries` is present, the loader ignores `includes` and `pipeline`.
This is `standard:llm-proxy-cached`:

```yaml
apiVersion: infra/v1
kind: InfraBundle
metadata:
  name: llm-proxy-cached
spec:
  entries:
    - id: cache
      type: infra_middleware
      ref: standard:llm-cache
      wraps: [llm]
    - id: llm
      type: llm_provider
      ref: standard:openai
```

### `for` and `per`

`InfraMiddleware.spec.for` is `llm` or `tool` (or a list). The plugin default is used when the field is omitted: cache, scheduler, and fault injection wrap `llm`.
`per` is `all` or `destination`. Cache is `all`; scheduler and fault injection are `destination`.

`mas-ctl infra list` prints installed refs (`--type llm` / `tool` / `bundle` / `middleware` / `runtime`, or a YAML kind). `mas-ctl infra show REF` prints one of those refs: connection fields and its pipeline, with params (`max_attempts`). A middleware ref prints its listed steps (no destinations, and no injected default retry). A RuntimeEngine ref prints the kernel fields it applies (`queue_depth`, `stream`), not a call pipeline. Missing destinations are omitted, not invented. `--connections` or `--pipeline` prints only that part. A `retry` step the runtime inserts when the pipeline omits one is marked `(default)`; an explicit retry is listed without that mark.

`mas-ctl infra resolved` prints the pipeline a session wraps (workspace refs, `--infra-ref`, Flavour bind, leftover `spec.control`) — the same wrap as `chat` / `run-mas`, including the default retry when the pipeline omits one. Each LLM and tool chain, and each agent's comm row when a MAS or Agent file is passed. `--type llm` / `tool` / `agents` hides the other sections. The comm column is how the agent is reached: the layers of the agent's Flavour [chain](#rows-a-flavour-binds) (`bind.agents.<id>.agent_comm`, else `bind.agent_comm`), bottom first, for an agent on a chain; the `protocol` of an agent reached at an A2A server; the row `protocol` for an agent at its own `url`; else the library default `agent_comm` plugin (`local`). An agent linked on chains also shows its name on the bottom layer of each one it joins. `--flavour NAME|PATH` selects the Flavour, as on `run-mas`. `api_base` and tool `url` print scheme, host, and path only:

```bash
mas-ctl infra show standard:openai --pipeline
mas-ctl infra resolved --infra-ref arm.yaml --infra-ref standard:llm-cache
mas-ctl infra resolved --json
```

## LLMProxy models

```yaml
apiVersion: infra/v1
kind: LLMProxy
metadata:
  name: openai-direct
spec:
  protocol: openai
  proxy:
    api_base: https://api.openai.com/v1
    api_key: {secret: openai}
  models:
    mappings:
      default: gpt-4o-mini     # agents may write model: default
    allowed: [gpt-4o, gpt-4o-mini]
    defaults:
      embed: text-embedding-3-small
```

| Key | Meaning |
|-----|---------|
| `models.mappings` | Logical name → provider model id. The resolver follows chains (`default → mini → gpt-4o-mini`); a cycle is an error |
| `models.served` | The models this endpoint serves: rows of `model` (the real model), `alias` (the name the endpoint is called with), `hints` and an optional `context_window`. See [Served models](#served-models) |
| `models.allowed` | Model ids this leaf serves (`available` on `LLMLocal`). `"*"` (or `["*"]`) discovers them from the endpoint, see [Discovering models](#discovering-models). With one leaf the list is informational. With several leaves it is the claim list the router uses |
| `models.defaults.llm` / `.embed` | Default chat and embedding model ids. `defaults.llm` fills Agent/MAS `model: any` after the experiment pin and before workspace `config.yaml` |
| `models.generation` | Output-token, context-window, and pricing policy; see [LLM output-token policy](#llm-output-token-policy) |

Other `spec` fields:

- `spec.proxy.timeout` (seconds) sets the HTTP timeout for LLM calls. Unset, the http transport's own budget applies: 30 s to connect and 300 s between bytes read.
- `spec.proxy.api_key` is a SecretRef (default `{secret: openai}`). The protocol layer reveals it at the request and does not store the value.
- The key goes over https, or over plain http to a loopback host (`localhost`, `127.0.0.0/8`, `::1`). A call to `http://` on any other host fails (`PLAIN_HTTP_KEY`, naming the host) before anything is sent. There is no escape setting. The OTLP exporter follows the same rule for secret headers.
- `spec.protocol` selects the wire-protocol plugin and defaults to `openai`. `groq`, `openrouter`, `xai`, `litellm`, `cerebras`, `mistral`, `vllm`, and `huggingface` inherit the openai chat-completions layer and only change the host and key name; Ollama still uses `protocol: openai`. `databricks` posts that same body at `/serving-endpoints/{name}/invocations`. `protocol: anthropic`, `gemini`, `azure`, `bedrock`, `vertex`, and `openresponses` are the same shape with their own POST: a url expands to `[http, <protocol>]`. Azure classic uses `/openai/deployments/{name}/chat/completions` and `api-key`; a host that already ends in `/v1` keeps `/chat/completions`; `proxy.auth: bearer` sends `Authorization` instead. Bedrock posts Converse with a bearer token (`AWS_BEARER_TOKEN_BEDROCK`; no SigV4, and `stream: true` returns the whole text in one chunk). Anthropic and Bedrock send `temperature`, `top_p` and `top_k` only when the spec sets them and the [model catalog](llm-model-catalog.md) does not mark them unsupported (current Claude models do); set anything else through `extra`. Anthropic marks the system prompt, the last tool and the last two user turns for prompt caching by default, and counts cache tokens as prompt tokens; `prompt_cache_breakpoints`, `prompt_cache_retention` and `prompt_cache_key` tune it, see [LLM prompt cache](llm-prompt-cache.md), and each protocol's mapping is in [LLM providers](llm-providers.md); a refusal, or a tool call cut off by `max_tokens`, is a failed call. Gemini replays function calls with the skip-validation thought signature and treats an error body on HTTP 200 as a failed call. Anthropic and Gemini do not map `reasoning` or round-trip thinking blocks. Vertex posts generateContent at the project path with a bearer token (`VERTEX_ACCESS_TOKEN`, `proxy.project`). Open Responses posts `/responses` with typed items, stateless (`store: false`), and replays a reasoning item's `encrypted_content` with its tool call. The protocol layer posts through the http transport's `client` / `aclient`. A `structured` wrap layer (Flavour `bind.llm` `{stack: NAME}`) asks for schema-conforming JSON and puts a validated `parsed` object on the completion.

`env:` prefixes and `*_env` keys are validation errors. Write a SecretRef for a secret, or a plain overlay value for a host.

### Routing models

With `models.served` rows an agent names a model and gets it. A `model_router` plugin under `models.router` picks
the model for **each call** instead, among the served rows of the infra (every leaf of the stack).

```yaml
spec:
  models:
    served:
      - {model: gemma4, alias: gemma-worker, hints: [cheap, local]}
      - {model: gpt-4o, hints: [strong]}
    router:
      type: rules
      params:
        rules:
          - {when: {tools: true}, use: strong}      # a hint of a served row, or a model name
          - {when: {max_prompt_chars: 200}, use: cheap}
        default: cheap
```

The router sees the call (the model asked for, the messages, whether tools are offered, the modalities the
messages carry) and the candidates (real model, hints, the catalog entry of the model). It returns a candidate
model; the call goes out under that row's alias. A router that returns the model asked for leaves the call as it
was. Without `models.router`, nothing changes. Retry, cache and the scheduler still wrap the call, as they do for
any call; the modality and window checks of the provider apply to the model that was picked.

| Router | What it does |
|--------|--------------|
| `rules` | The first rule a call matches names the model, by hint or by model name. `when` keys: `modalities`, `tools`, `min_prompt_chars`, `max_prompt_chars`. A call no rule matches goes to `default`, else to the model it asked for |

One router per stack: leaves that declare one must declare the same. A router with no `models.served` row is an
error. A router plugin is a `model_router` plugin of a library (contract: `mas.runtime.contracts.model_router`,
`ModelRouter.route(request, candidates)`). It is synchronous and may block: the runtime runs it on a worker thread.
Wrapping an open-source router is a plugin that calls the project's own library or service.

The binding, from the schema:

<!-- schema-fields: runtime/infra.schema.yaml#/properties/spec/properties/models/properties/router -->
| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `type` | `string` | yes |  | Name of the `model_router` plugin (`rules` ships with library-standard). |
| `params` | `object` | no |  | Parameters of that plugin, checked against its `PARAMS_SCHEMA` when the infra loads. |
| `failover` | `boolean` \| list of `string` | no | `false` | Off by default. When the model the router picked fails with a transient or unavailable failure, the call runs again on another served model: `true` takes them in the order of `models.served`, a list names the order (served names or aliases). A model that failed is not tried again for that call; the last failure propagates when none is left. The failed attempts are listed in `cache_events` of the call's record (`layer: fallback`). It is the `fallback` layer: a `fallback` step `per: all` on the infra pipeline does the same without this key. |
<!-- /schema-fields -->

Failover is the `fallback` layer over the served models as routes; it is off unless `models.router.failover` is set: `true` (the order of `models.served`) or a list of served
names (that order). When the picked model fails with a transient or unavailable failure, the call runs again on the
next model that has not failed; a refusal of the request (a 4xx, a policy) is never failed over. The last failure
propagates when none is left. The failed attempts are listed in `cache_events` of the call's record
(`layer: fallback`, one stamp per failed route).

The same layer works on the infra pipeline without a router. A `fallback` step with `per: all` (and `for: [llm]`) sends
an LLM call to the next route of its model when a route fails: the routes of a model are the plugins that serve it,
explicit claims before discovered ones before the catch-all (`route_table`). The shared layers that react to a failure
(`retry`, `circuit_breaker`, `fallback`) wrap the provider exchange of the call, not the assembly of its messages; the
response cache above them wraps the whole call. A shared breaker (`circuit_breaker` with `per: all`) counts the call, under the logical name
`llm:<model>`: a breaker placed `per: all` has the priority 95 when it sets none, above the fallback's 90, and a
pipeline that gives it a priority under the fallback is refused (when it is built, and by `mas-ctl validate`), because
under the fallback it would count each route the call tries and, once open, end the call before another route runs.
A breaker on a leaf (`per: destination`)
marks that route unavailable: the next calls skip it without asking the endpoint, until its probe.

### LLM retry

Retry is a `retry` layer on the infra pipeline, not a field on `spec.proxy`
(`api_base`, `api_key`, `timeout`). Default steps load when the pipeline
omits retry. Prefer listing the layer. See [reliability.md](../references/reliability.md).

### Served models

A gateway often serves a model under a name of its own (`gemma-worker`) that says nothing about the model. Declare
both in `models.served`: the **real model** and the **alias** the endpoint is called with.

```yaml
spec:
  proxy: {api_base: https://gateway.example.com/v1, api_key: {secret: GATEWAY_KEY}}
  models:
    served:
      - model: gemma4               # the real model: a model catalog id or alias
        context_window: 131072      # what this deployment serves, if less than the catalog says
        alias: gemma-worker         # what the endpoint is called with (default: the model)
        hints: [gemma, cheap]       # labels an agent can ask for
      - model: gpt-4o
        hints: [smart]
```

| Field | Meaning |
|-------|---------|
| `model` | Required. The real model, by its [catalog id](llm-model-catalog.md#naming) or an alias of it. An agent writes this name; routing claims it. The [model catalog](llm-model-catalog.md) data (context window, pricing, settings) is read for it |
| `alias` | The name sent to the endpoint. Defaults to `model`. The alias resolves to the real model's catalog entry too, so a call made by the alias gets the same window, pricing and settings |
| `context_window` | Optional. The input window this deployment serves the model with, when it is smaller than the catalog's (a vLLM started with `--max-model-len`). It applies to calls made by the alias; the real model's own entry is unchanged. `models.generation.context_window` is the same override for every model of the endpoint |
| `hints` | Labels for `spec.models[].hint` |

A leaf with `models.allowed: "*"` on a LiteLLM gateway needs no row for a model the catalog knows: the discovery also
reads the gateway's `model/info` (next to `models`, same key) and teaches the catalog which model stands behind each
name (`gemma-worker` is `hosted_vllm/google/gemma-4-26B-A4B-it`, so it is `google/gemma-4-26B-A4B-it`). It is best
effort and silent: an endpoint without `model/info`, or a model the catalog does not know, keeps the warning above.
A row still wins, and is where `context_window` goes: the gateway does not report the window it was started with.

A row gives `models.mappings` the line `model: alias`; a row and a mapping that disagree for one model is an error.
`models.allowed` still limits which names the leaf claims; a served `model` and its `alias` are claimed too.

`mas-ctl validate` warns for a served `model` the model catalog does not know (`gemma` is not a catalog name; `gemma4`
is), for a `mappings` line that no row covers and whose names the catalog does not know, and for an agent
`spec.models[].model` the catalog does not know (the agent check cannot see an infra that serves the alias, so it is a
warning).

**`models.mappings` alone still works** (an alias name is mapped to a provider id, as before). The real model behind
the alias is then unknown, so a mapping whose names the catalog does not know leaves one warning: add a `served`
row. A served `model` the catalog does not know leaves one warning too; set `models.generation` to give its limits.

**Model hint.** An agent that does not care which model, but wants a kind, writes a hint:

```yaml
spec:
  models:
    - id: main
      model: any
      hint: cheap      # the first served row whose hints hold "cheap", or whose model name contains it
```

The hint is used only when `model` is `any` or omitted, after an explicit model and before the MAS, experiment and
infra defaults. Rows matching on `hints` win over rows matching on the model name. Several different models at the
same level, or no match, is an error that lists the choices. A hint is never sent to the endpoint.

### Discovering models

`models.allowed: "*"` (the string, or the list `["*"]`) asks the leaf's endpoint which models it serves, the way `tools: "*"` discovers a tool server's tools. How the endpoint is asked belongs to the leaf's `protocol`: its provider plugin builds the request and reads the reply. It runs once per `api_base` per process, when the LLM providers are set up for a run, and the ids are kept for the process. A leaf with `"*"` claims the discovered ids and its mapping keys; with several leaves the router uses that claim list.

| Protocol | Request | Notes |
| --- | --- | --- |
| `openai`, `openresponses` and the OpenAI-compatible kinds (`litellm`, `vllm`, `groq`, `openrouter`, `mistral`, ...) | `GET {api_base}/models`, `Authorization: Bearer <key>` | the OpenAI list `{"data": [{"id": ...}]}`. `openresponses` has no list of its own, so a server must serve the OpenAI one |
| `anthropic` | `GET {api_base}/models?limit=1000`, `x-api-key` and `anthropic-version` | the same list shape |
| `gemini` | `GET {api_base}/models?pageSize=1000`, `x-goog-api-key` | only the models that support `generateContent`, without the `models/` prefix |
| `azure` | `GET {api_base}/models`, `api-key` (or bearer with `auth: bearer`) | only on a `/openai/v1` endpoint; classic deployments cannot be listed |
| `vertex`, `bedrock` | not supported | their model lists need another host and another sign-in: map the names. A warning says so and the run continues |

A provider kind that is not an HTTP protocol of the library has no listing either: the warning says so. A plugin adds listing by defining `model_listing(api_base, params)` on its provider class, returning a `ModelListing` (URL, extra headers, query, parser, and `key_header`, the name and prefix of the header the key travels in; the runtime reveals the key and sets that header) or raising `ModelListingUnsupported`.

```yaml
apiVersion: infra/v1
kind: LLMProxy
metadata:
  name: gateway
spec:
  proxy:
    api_base: https://gateway.example.com/v1
    api_key: {secret: GATEWAY_KEY}
  models:
    allowed: "*"
```

A short name an agent writes (`claude-haiku-4-5`, `gpt-4o`) that no `models.mappings` line covers resolves to a discovered id:

1. An exact discovered id is used as is.
2. Otherwise a discovered id matches the name when the name equals one whole `/`-separated segment (`gpt-4o` matches `azure/gpt-4o`, not `azure/gpt-4o-mini`), or when the id's last segment, without its `-YYYYMMDD` date and `-vN` version suffixes, equals the name or ends with `.` and the name (`claude-haiku-4-5` matches `bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0`).
3. One match is the model. Several matches are an error that lists them: add a `models.mappings` line for the name.
4. No match leaves the name unchanged, and the endpoint answers for it.

A mapping always wins over discovery, and a model a leaf lists, maps or serves wins over a model another leaf discovered (two leaves that list the same name are still an error). If discovery fails (network error, a non-200 status, a reply that is not the list), the run logs one warning naming the endpoint and continues with the explicit mappings only. A leaf with `"*"` and no `api_base` is not discovered. Mixing `"*"` with model names is an error.

An empty `models.allowed` is unchanged: that leaf is the default owner of every model name.

## Bundles

An infra bundle lists other infra files:

```yaml
apiVersion: infra/v1
kind: InfraBundle
metadata:
  name: dev-stack
spec:
  includes:
    - llm-proxy.yaml
    - otel-collector.yaml
    - tool-registry.yaml
```

Reference a bundle from workspace `config.yaml` or CLI `--infra-ref`, not from Agent or MAS manifests.
`includes` entries are paths (relative to the bundle file) or library refs such as `standard:openai`.
A bundle that includes itself, directly or indirectly, is an error.
`spec.pipeline[]` lists middleware refs, or inline `{layer, params}` objects, that wrap the merged result, outermost first.

## Relative refs and anchor

Filesystem infra refs (for example `infra/llm-cache-write.yaml`) resolve **only** relative to one of two places:

1. The explicit **`anchor=`** passed to `resolve_infra_refs`. This is typically the MAS or agent app root, the parent of `mas.yaml` or `agent.yaml`.
2. The discovered **workspace root**, when `anchor` is omitted and `config.yaml` was found.

If the file is not found there, the resolver searches these places in order:

1. the workspace root
2. `<workspace>/infra/`
3. `<workspace>/config/infra/`
4. the anchor
5. the anchor's parent
6. `$XDG_CONFIG_HOME/mas/infra/` (default `~/.config/mas/infra/`)

Library refs (`standard:openai`) resolve from installed manifest libraries.

The process **working directory is not used** to locate infra YAML files.
Relative infra paths therefore stay tied to the application anchor when `mas-ctl`, benchmarks, or tests run from another directory.

Relative `cache_path` and `path` values on `InfraMiddleware` `spec.params` become absolute at load time.
They resolve against the **directory that contains that infra YAML file**, not the working directory.
See the [LLM cache reference](../references/llm-cache.md).

## A2A agent endpoints

An `Application` infra manifest can name external agent endpoints, so the MAS topology holds no deployment URLs:

```yaml
apiVersion: infra/v1
kind: Application
metadata:
  name: a2a-agents-local
spec:
  endpoints:
    weather-oracle:
      protocol: a2a
      url: http://127.0.0.1:9005
```

Each agent-keyed endpoint needs `url` and `protocol`.
A Flavour can also link an agent to an endpoint row instead; see [Rows a Flavour binds](#rows-a-flavour-binds).
Optional fields:

- `usage`: `connect` (default), `listen`, or `[connect, listen]`.
- `headers`.
- `timeout` (seconds).

Canonical sample: [`library-samples/infra/a2a-agents.yaml`](https://github.com/ioc-project/mas-lab/blob/main/library-samples/infra/a2a-agents.yaml).

Reference the endpoint from an agency entry in the **MAS** manifest:

```yaml
# mas.yaml (fragment)
spec:
  agency:
    agents:
      - id: weather-oracle
        endpoint: weather-oracle   # the Application row that hosts it; no Agent spec here
```

`usage: listen` on an in-process `run-mas` agent binds that URL for interrogation.
See [A2A internals: Exposure topology](../a2a/developer.md#exposure-topology).

### Not used yet

The current resolver is static and manifest-based.
Directory discovery and search or composition plugins are not shipped.

## Rows a Flavour binds

Experimental. An `Application` row can also describe a server or endpoint that
agents talk *over*: a SLIM node, an in-process channel, an HTTP url, an A2A server, or
the A2A layer over a node. Name the row by what it is, never by an agent. The row's
`usage` is its capability: `connect`, a server we can dial that serves agents;
`listen`, infrastructure on which we can host the agents we run. Default `connect`,
as on every Application row. Infra only declares the row; a Flavour's
[`spec.bind`](flavour.md#bind) links agents to it and says what this deployment does
for each one, within that capability. A row is a layer only because the Flavour
names it.

```yaml
apiVersion: infra/v1
kind: Application
metadata: {name: desk}
spec:
  endpoints:
    desk-node: {protocol: slim, url: "http://127.0.0.1:46357", identity: acme/lab/desk, secret: {secret: slim},
                usage: [connect, listen]}
    desk-a2a: {protocol: a2a-rpc, usage: [connect, listen]}
    desk: {protocol: "a2a+slim", url: "http://127.0.0.1:46357", identity: acme/lab/desk, secret: {secret: slim},
           usage: [connect, listen]}
    outage-server: {protocol: a2a, url: "http://127.0.0.1:9003", usage: [connect, listen]}
    agent-hub: {protocol: http, url: "https://hub.example.test/a2a/{agent}", usage: connect}
```

`protocol` is the layer plugin (`slim`, `local-group`, `http`, `a2a`, `a2a-rpc`); every other
field but `usage` is a param of that layer, checked by the plugin.
A row may name a stack in one word: `protocol: a2a+slim` reads top first, *A2A over SLIM*, and is the chain
`[slim, a2a-rpc]`; the row's node fields are the bottom layer's params, and card fields (`description`,
`version`, `skills`, `card`, `manifest`) go on `a2a-rpc`, so `desk` above is the same as the two
rows `desk-node` and `desk-a2a` bound as `[desk-node, desk-a2a]`. A name above the bottom is a layer, so `a2a` there is
the slimrpc layer (`a2a-rpc`), while `a2a` alone stays the SDK client of one url. A string param may hold
`{agent}`, replaced by each agent's id, so one row serves many agents (`agent-hub`
above); it is the only placeholder, and a Flavour can override a row's params per
agent. The agent id goes in as it is, never encoded, so an agent whose id holds
anything but letters, digits, `.`, `_` and `-` (a `/`, `?`, `#`, a space) cannot fill
`{agent}`: ctl refuses that row for it. That is the url grammar. A layer that names
agents has its own, stricter or looser: `slim` also refuses a `.` in the service of
`identity` and in the agent id, and `local-group` takes any name part
([Flavour](flavour.md#bind)). ctl checks every layer of a chain for every agent it
carries, whether or not the row uses `{agent}`. A transport that only connects (`http`) refuses a row that declares `listen`.
Layer params that a naming transport reads:

| Param | Meaning |
| --- | --- |
| `identity` | Three-part `org/ns/service` (`slim`, `local-group`). Each agent is `<identity>/<agent_id>`. |
| `url` | The node or server (`slim`, `http`, an A2A server). Plain HTTP only on `127.0.0.1`, `localhost`, `::1`. |
| `secret` | A SecretRef. The layer reveals it when it starts. |

The schema requires `protocol` on every row and cannot require `url`: an agent-keyed
row and an endpoint row differ only by their key (an agent id of the MAS, or an
endpoint name), and an infra document is validated without its MAS. The `a2a-rpc` row
and an in-process channel have no address. ctl refuses an
agent-keyed row without a `url` when it applies the Flavour, where it knows the agent
ids, and the plugin of an endpoint row that needs a `url` refuses the row without one.

A secret field holds a SecretRef, never a value. A listed HTTP auth header cannot be a literal string. A URL must not carry userinfo. A missing required secret stops the run and names the secret. A row
resolves to an `agent_comm` link first, then a `layer`
([the rule](../references/comm-stack.md#stack)). So `a2a` (a one-row chain on an A2A
server) is the A2A SDK client at its url, the same as an agent-keyed `a2a` row, and
`a2a-rpc` is the A2A SDK over the `slim` node below it (the slimrpc binding).

Every local agent on a chain gets its own instance of the layers and its own
receive; what the layers share (the SLIM node connection, the in-process fabric) is
created once per chain and session and closed after the last agent's layers stop.
Each distinct chain gets one handle. An agent that delegates gets a link on the chain
of each agent it delegates to that the Flavour dials (`connect`).
`mas-ctl serve` refuses an agent on a stack chain; run it with `run-mas`.

Walkthrough: [Tutorial 7](../tutorials/07-slim-link/README.md).
Plugin cards: [`slim`](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/slim/slim.md),
[`http`](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/http_layer/http.md),
[`a2a-rpc`](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/a2a/a2a-rpc.md).

## Separation from Flavour

| Infra | Flavour |
|-------|---------|
| **Where** (URLs, keys env names, registry paths) | **How** (protocol, OTel backend choice, tool-server policy) |
| Shared across flavours | Selected per deployment profile |
| Declares the rows that exist | `bind` names the rows a session rides |

## LLM cache middleware

Record and replay LLM responses with `kind: InfraMiddleware` and `layer: llm_cache`.
Attach it with `--infra-ref` or workspace `infra_refs`.
The guide is [llm-cache.md](llm-cache.md) (record and replay walkthrough, manifests, pipeline order).
The reference is [llm-cache.md](../references/llm-cache.md).

Only `InfraMiddleware` refs add pipeline steps.
Provider refs (`LLMProxy`, `standard:openai`, `standard:ollama`) do not.
With one cache middleware, the order of provider and cache `--infra-ref` is equivalent.
With several middleware refs, the **first merged ref is outermost**.
Refs listed under workspace `middleware` append after the `infra_refs` steps.
See [llm-cache.md: Pipeline order](llm-cache.md#pipeline-order).

## LLM scheduler middleware

Pace live `LLM_CALL` after cache and routing with `layer: llm_scheduler`.
Stack it **inside** `llm_cache` so replay never waits on a slot.
`spec.params` is that plugin's constructor kwargs (`max_in_flight`, `state_path`),
not a shared Infra field — same shape as `llm_cache` and `fault_inject`.
The guide is [llm-scheduler.md](llm-scheduler.md).

## Tool cache, tool scheduler and tool loop guard

Three layers wrap tool calls the way `llm_cache` and `llm_scheduler` wrap model calls (`for: [tool]`).

- `layer: tool_cache` answers a tool call that was already answered, so the tool does not run again. It caches only the tools whose plugin declares a `cache_version`, and never delegation or `send`. The reference is [tool-cache.md](../references/tool-cache.md).
- `layer: tool_scheduler` limits how many calls of a group of tools run at once, across processes, in arrival order. The reference is [tool-scheduler.md](../references/tool-scheduler.md).

- `layer: tool_loop_guard` steers a model that repeats the same tool call, then refuses the call and ends the turn. The reference is [tool-loop-guard.md](../references/tool-loop-guard.md).

Stack `tool_cache` outside `tool_scheduler`, so a hit never waits for a slot, and `tool_loop_guard` outside `tool_cache`, so a call the cache answers still counts as a repeat.

## Fault-injection middleware

`layer: fault_inject` fails a fraction of `LLM_CALL`s with a synthetic HTTP error, for reliability experiments.
The bundled ref is `standard:chaos-lite`.

| Param | Default | Meaning |
|-------|---------|---------|
| `rate` (alias `failure_rate`) | `0` | Probability (0-1) that a call fails |
| `status_codes` (alias `errors`) | `[503]` | Status code reported; only the first entry is used |
| `message` | `injected fault` | Error text |

```yaml
apiVersion: infra/v1
kind: InfraMiddleware
metadata:
  name: chaos-lite
spec:
  layer: fault_inject
  for: llm
  per: destination
  params:
    rate: 0.05
    status_codes: [503, 429]
    message: chaos-lite injected fault
```

## CLI overrides

Address resolved infrastructure with the same root-qualified syntax:

```bash
mas-ctl chat agent.yaml \
  --override 'infra:spec.tool_servers[id=mcp].port=9100'
```

This patches the effective in-memory infrastructure.
It does not modify the referenced YAML file.

Middleware parameters are under `infra:spec.pipeline[layer=llm_cache].params`, and runtime profile values under `infra:spec.runtime_engine`. All resolved resources survive these patches. To patch a standalone infra leaf, use [`mas-ctl compile`](../cli/compile.md#other-manifest-kinds) with `manifest:`.

For reusable infra changes, use an Overlay with `target.kind: Infra`.
Put root-qualified assignments under `spec.overrides`; see the [Overlay manifest reference](overlay.md).

`--connect NAME=a2a://...` and `--connect NAME=mcp://...` are a **CLI shortcut** for the Application `usage: connect` and ToolServerRegistry `usage: connect` fields.
They expand to `--override infra:...` and merge into the effective infra document.
They are not a second resolver.
Flavour stays `local` until an Application endpoint, from YAML or `--connect`, names a remote collaborator.
A SLIM node is a [row a Flavour binds](#rows-a-flavour-binds), not a `--connect` scheme.

## LLM output-token policy

`LLMProxy` and `LLMLocal` can declare `spec.models.generation`.
It is the operator policy for output tokens on every model that the endpoint serves.
Without it, the runtime sends no limit unless an agent sets one, and the server default applies.

| Key | Effect |
|-----|--------|
| `max_tokens` | Default budget when `spec.models[]` sets none |
| `max_completion_tokens` | Default answer + reasoning cap; wins over `max_tokens` |
| `max_output_tokens` | Ceiling. The runtime lowers every value to it with a warning, including `--max-tokens` and `MAS_LLM_MAX_TOKENS`. When the [model catalog](llm-model-catalog.md) also lists a `max_output_tokens`, the lower of the two applies |
| `on_truncation` | Default truncation policy: `ignore`, `warn`, `error`, `escalate`, or an object `{action, factor, max_tokens, retries}` |
| `context_window` | Input-window override for models on this endpoint. A `spec.models[].context_window` on the agent wins; otherwise the model catalog, then a `128000` fallback with a warning |
| `pricing` | Cost-estimate override in USD per million tokens: `input_per_million_tokens`, `cached_input_per_million_tokens`, `output_per_million_tokens`. Replaces catalog rates |

This example fits a shared vLLM server started with `--override-generation-config '{"max_new_tokens": 8000}'`.
The ceiling matches the server, so no request asks for tokens the server would not give:

```yaml
apiVersion: infra/v1
kind: LLMProxy
metadata:
  name: shared-vllm
spec:
  proxy:
    api_base: http://vllm.example.com:8000/v1
    api_key: {secret: vllm}
  models:
    generation:
      max_tokens: 4096
      max_output_tokens: 8000
      on_truncation:
        action: escalate
        retries: 1
```

When several refs merge, later refs override earlier ones key by key.
For a single run, patch the effective infra instead of editing the file:

```bash
mas-ctl chat agent.yaml \
  --override 'infra:spec.models.generation.max_output_tokens=4000'
```

[agent.md: Output-token limits](agent.md#output-token-limits) covers agent fields, precedence, and how to spot a budget that is too small or too large.

## Local tool source

`standard:local-tools` is implicitly merged into infra for every run.
It provides `tools_dir: tools` and `skills_dir: skills`, relative to the app root.
Skill scripts run with the working directory `skills_state_dir/<session id>/`
(default: `skill-state` in the run's folder; without a run, the XDG state root's `mas/skill-state`), not the skill folder.
A script finds its own folder through `MAS_SKILL_DIR` and its session directory through `MAS_SKILL_STATE_DIR`.
Override either path with another `ToolServerRegistry` entry that uses `protocol: local`.
A consumed non-local `usage: connect` server replaces the implicit local
provider. A usable server whose protocol has no provider is an error.
A `usage: listen` server is not a client.
Add an explicit local `tools` claim to keep both.

```yaml
apiVersion: infra/v1
kind: ToolServerRegistry
metadata:
  name: local-tools
spec:
  tool_servers:
    - id: local
      protocol: local
      tools_dir: tools
      skills_dir: skills
```

## ToolServerRegistry

A `ToolServerRegistry` says **where** a remote tool process lives.
It does not hold the tool's advertise contract ([tool.md](tool.md)).
The agent manifest does not declare tool providers.

Full field reference: [tool-server-registry.md](../references/tool-server-registry.md).
Schema fragment: [`infra-tool-server.schema.yaml`](../schemas/runtime/fragments/infra-tool-server.schema.yaml).

```yaml
apiVersion: infra/v1
kind: ToolServerRegistry
metadata:
  name: mcp-localhost
spec:
  tool_servers:
    - id: localhost-mcp-tools
      protocol: mcp
      usage: connect
      transport: streamable-http
      url: http://127.0.0.1:9001/mcp
      timeout: 30
      follow_pagination: true
      cache_scope: private
      # headers:
      #   Authorization: {secret: {name: mcp-upstream, key: bearer, prefix: "Bearer "}}
```

Canonical sample: [`library-samples/infra/mcp-localhost.yaml`](https://github.com/ioc-project/mas-lab/blob/main/library-samples/infra/mcp-localhost.yaml).
It sets only the required connection fields, and runtime defaults supply the optional policy.

| Field | Default | Meaning |
| ------- | --------- | --------- |
| `id` | required | Stable infra key for the remote tool server |
| `protocol` | required | `mcp` for an MCP server, `local` for app-local tool/skill directories |
| `name` / `description` | `id` / none | Display name and free text |
| `usage` | `connect` | `connect`, `listen`, or `[connect, listen]` |
| `transport` | `streamable-http` | `stdio` \| `streamable-http` \| `sse` \| `http`; `slim` when the url is `slim://` |
| `url` / `endpoint` | none | HTTP/SSE URL (manifest), or `slim://<org>/<ns>/<name>` for a server on a SLIM node. A plain overlay value |
| `slim` | none | With a `slim://` url: the node `url`, this client's `identity` and a `secret` reference (the params of the `slim` layer) |
| `host` / `port` | `127.0.0.1:9001` | Listener address for `usage: listen` |
| `tools_dir` | `tools` | Tool manifest directory (`protocol: local`, or served when deploying) |
| `skills_dir` | `skills` | Skill directory (`protocol: local`) |
| `skills_state_dir` | `skill-state` in the run folder, else `$XDG_STATE_HOME/mas/skill-state` | Skill script state (`protocol: local`). Each session's scripts run in `<skills_state_dir>/<session id>/`; relative paths resolve against the app root |
| `command` / `args` / `env` / `cwd` | none | stdio process |
| `headers` | `{}` | Omit unless auth is needed. Secrets: a SecretRef (listed HTTP auth headers cannot be a literal string) |
| `timeout` | `30` | Per-call timeout (seconds) |
| `follow_pagination` | `true` | Walk MCP `nextCursor` and flatten |
| `cache_ttl_ms` | omit | Client list-cache TTL in ms (`0` disables; omit uses the server's `ttlMs`, else 60 s; `notifications/tools/list_changed` or a failed tool call drops it sooner) |
| `cache_scope` | omit | `public` \| `private` (private keys the list cache by user) |
| `tools` | `"*"` | Discover all names, or declare an explicit list in infra |

`--infra-ref` loads this document into `ResolvedInfra.tool_server_registry`.
The `usage` values behave as follows:

- `connect` connects to a remote endpoint (CLI `--connect`).
- `listen` starts the local server (CLI `--listen`).
- `[connect, listen]` does both.

The runtime discovers the names that MCP advertises unless `tools` is set.

A `url` picks the layers under MCP: `http://` or `https://` is `[http, mcp]`, and `slim://<org>/<ns>/<name>` is `[slim, mcp]`
(the server's name on the node, with the `slim` block for the node, identity and secret). See
[slim](https://github.com/ioc-project/mas-lab/blob/main/library-ioa/src/library_ioa/plugins/slim/slim.md#mcp-over-slim).

[`library-samples/infra/tool-providers.yaml`](https://github.com/ioc-project/mas-lab/blob/main/library-samples/infra/tool-providers.yaml) is a `ToolProvider` sample (semantic name → Python class).
`mas-ctl` does not read it in this release; see [Kinds](#kinds).

## Deprecated spellings

**Current approach.** A call pipeline is a list of layers, bottom first. Each
step is `{layer: NAME, for: [llm, tool, send], per: all | destination, params: {...}}`.
`retry`, `circuit_breaker`, `llm_cache`, `llm_scheduler`, `fault_inject` and the
impair layers are registered as plugin type `layer`.

Each old spelling still works and warns once; the list of them, with the release that
deprecated each and the release that removes it, is [Deprecations](../references/deprecations.md).
What to know while they work:

- `spec.control.retry` and `spec.control.circuit_breaker` are applied as pipeline steps, with one warning. Fields keep
  their names; see [reliability.md](../references/reliability.md#spec-knobs).
- A layer class that does not derive from `LayerBase` loads and warns once.

**Moving a library row.** Register the plugin as `layer` and let the class (or the
row's `attributes`) say where it sits:

```yaml
# before
- type: infra_middleware
  name: my_step
  module: my_pkg.steps
  class: MyMiddleware

# after
- type: layer
  name: my_step
  module: my_pkg.steps
  class: MyLayer            # derives LayerBase
  attributes:
    per: destination
    call_kinds: [llm]
    priority: 50
```

A layer row can also tell the runtime what the layer is for, so the runtime
names no layer. These are `attributes` of the `layer` row:

| Attribute | Meaning |
| --- | --- |
| `per`, `call_kinds`, `priority` | Where the layer sits (see above). |
| `shared_priority`, `shared_above` | Class attributes of a layer that counts a whole call when placed `per: all`: the priority its shared copy gets when it sets none, and the layers (by name) it must wrap whatever priority it is given. The circuit breaker declares 95 and `fallback`; a pipeline that puts it under the fallback is refused. See [Routing](../references/routing.md). |
| `default_steps` | Steps a run gets when its pipeline names none of them. `retry` declares its LLM and tool defaults this way. |
| `control_key` | The deprecated `spec.control.<key>` this layer answers to (`retry`, `circuit_breaker`). |
| `retry_overlay` | The layer takes the LLM retry overrides (`MAS_LLM_HTTP_*`). |
| `stores_llm_responses` | The layer is the response cache (`--cache-read` / `--cache-write` insert it). |
| `paces_llm_calls` | The layer is the scheduler. |
| `provides`, `requires_below`, `recommends_below`, `why` | Lists of capability names. A layer lists what it gives to the layers above it (`provides`), what some layer below it must give (`requires_below`, strict: only when it cannot work without it; say why in `why`) and what makes it work better (`recommends_below`: never refuses, shown as advice in the compile header). A chain where a need is not met refuses to build and names the layer and the capability. Priority still orders the chain; this says what that order must satisfy. Checked for call pipelines, for agent stacks when they are built, and by `mas-ctl` when it binds a Flavour chain (one line: layer, capability, fix). Not checked for the partial protocol-only sub-chains. The declaration is optional and schema-checked in `library.yaml`: a layer that declares nothing is accepted and runs as before. |
| `role: transport`, `protocol_layer` | A transport (bottom) or a protocol layer. |

Design note. Priority numbers stay only to place layers that need no relation. Correctness is the declared
relation: a layer that must sit above another says `requires_below`, and a wrong priority or a missing layer fails
at bind. Rejected: replacing priority by a full partial order (more machinery, same checks) and naming the other
layer's id (it would tie one plugin to another; a capability name ties it to a kind).

A protocol plugin row (`agent_comm`, `tool_provider`) tells ctl which URL schemes
are its own, so ctl names no protocol:

| Attribute | Meaning |
| --- | --- |
| `protocol_name` | The `protocol:` value of the infra row `--connect` / `--listen` writes. |
| `url_schemes` | `{scheme: http scheme}`, e.g. a plugin's own scheme and its secure twin. |
| `proxy_fields` | Extra `proxy` fields an LLM protocol layer reads (Vertex: `project`, `location`; Azure: `deployment`, `api_version`, `auth`). ctl carries exactly the fields installed layers declare onto the resolved proxy. |
| `connect_as` | `endpoint` (an Application row) or `tool_server` (the `#fragment` names the tool). |
| `listen` | The scheme may be served with `--listen`. |
| `listen_hint` | What to do instead when it may not. |
| `row_issue` | `true`: the plugin class has `row_issue(row) -> str \| None`, one line saying what is wrong with an Application row of its protocol (a missing extra). ctl asks it when it validates or plans a run, and names no protocol. |

Rename the type in the row, derive the class from `LayerBase`, and write
`layer:` in the manifests that name it. A row registered under an old type (`infra_middleware`,
`circuit_breaker`) is not found as a layer.

## ArtifactLibraryRegistry

An `ArtifactLibraryRegistry` names remote skill and prompt libraries. Connection
details live here; the agent spec only holds selectors. Tokens are `SecretRef`
values, never literals. A workspace with none of these rows does not import
catalog code and makes no network call.

Full field reference: [artifact source](../references/artifact-source.md).
Schema fragment: [`infra-artifact-library.schema.yaml`](../schemas/runtime/fragments/infra-artifact-library.schema.yaml).

```yaml
apiVersion: infra/v1
kind: ArtifactLibraryRegistry
metadata:
  name: skill-libraries
spec:
  libraries:
    - id: team-skills
      protocol: http-index
      kinds: [skill, prompt]
      url: http://127.0.0.1:8765/
      trust:
        allow_scripts: false
        require_digest: true
        local: true
```

`mas-ctl library ls|pull|update|outdated|show` uses these rows. Pin a digest
with `@team-skills/pdf-tools@sha256:<hex>`. Scripts from a remote skill do not
run unless `trust.allow_scripts` is true.

## See also

- [LLM cache](llm-cache.md): `llm_cache` middleware guide
- [LLM scheduler](llm-scheduler.md): live-call in-flight and RPM caps
- [LLM cache reference](../references/llm-cache.md): parameters, pipeline model, implementation
- [ToolServerRegistry reference](../references/tool-server-registry.md)
- [Artifact source](../references/artifact-source.md)
- [Flavour manifest](flavour.md)
- [user-config.md](../user-config.md): workspace and `infra_refs`
- [Runtime engine manifests](runtime-engine.md): `RuntimeEngine` and `runtime_refs`
- [LLM model catalog](llm-model-catalog.md): per-model windows, ceilings, pricing
- Source: `ctl/src/mas/ctl/infra/models.py` and `ctl/src/mas/ctl/infra/resolve.py`
- Tutorials that use infra: [MCP tools](../tutorials/04-mcp-tools/README.md) and [A2A agents](../tutorials/05-a2a-agents/README.md)
