<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# `mas-ctl` command-line reference

`mas-ctl` runs, serves, and inspects a single agent or a multi-agent system (MAS) from YAML manifests. This page lists every flag. If this page and the code differ, `mas-ctl COMMAND --help` is correct.

Terms: a *manifest* is a YAML file that declares an agent or a MAS. An *overlay* is a small YAML file merged on top of a manifest (`-o`). A *Control* is a YAML file that holds observability and governance plugin lists; attach it with `--control`. A *flavour* is the glue that links the logic spec to the infra (its `bind`). An *infra bundle* is a YAML file that says where services live. A *session* is one conversation with an agent. A *checkpoint* is a saved session state. See the [glossary](../glossary.md).

## The three commands most people run

```bash
mas-ctl chat agent.yaml -q "What is 2+2?"      # one agent answers one query; the reply goes to stdout
mas-ctl run-mas mas.yaml -q "Plan a trip from Celestia to Verdantia" --trace   # a MAS answers; --trace prints the AGENT/LLM/TOOL exchange to stderr
mas-ctl serve agent.yaml --infra-ref infra/a2a-qa.yaml   # exposes the agent over A2A and keeps running
```

Related: [CLI overview](index.md), [config.yaml](../references/config.yaml.md), [observability (`events.jsonl`)](observability.md), [TUI](../ctl/tui.md), [CLI overrides](overrides.md).

## Task guide

### Run an agent

```bash
mas-ctl chat agent.yaml -q "What is 2+2?"
mas-ctl chat agent.yaml -i
```

`-q` runs scripted turns. `-i` opens a multi-turn prompt. The reply goes to stdout.

### Run a MAS

```bash
mas-ctl run-mas mas.yaml -q "Plan a trip from Celestia to Verdantia"
```

### Pass an overlay or a Control

An Overlay (`-o`) patches the agent, MAS, Flavour, or Control. A Control (`--control`) attaches observability and governance sets.

```bash
mas-ctl chat agent.yaml -o overlays/tools.yaml
mas-ctl chat agent.yaml --control controls/governance-hitl.yaml
mas-ctl chat agent.yaml --tool calculator
```

### Patch one field

```bash
mas-ctl chat agent.yaml --override '.agent.spec.context.role="security expert"'
mas-ctl run-mas mas.yaml --override '.mas.spec.workflow.entry=moderator'
```

See [CLI overrides](overrides.md) for the selector syntax.

### Watch the exchange between agent, model, and tools

```bash
mas-ctl chat agent.yaml -i --trace
```

The exchange log goes to stderr. Add `--trace full` to include payloads.

### Turn on the event log

```bash
mas-ctl chat agent.yaml -q "hello" --control native --run-dir runs/hello   # events in runs/hello/traces/events.jsonl
```

`events.jsonl` is the machine-readable run log. See [observability](observability.md).

### Save and resume a session

```bash
mas-ctl chat agent.yaml -i --checkpoint-dir ckpt --save-checkpoint
mas-ctl checkpoint list ckpt
mas-ctl checkpoint resume ckpt/<file>.json
```

`--save-checkpoint` writes one checkpoint after each turn.

### Serve an agent over A2A

```bash
mas-ctl serve agent.yaml --infra-ref infra/a2a-qa.yaml
```

The infra bundle must declare an Application endpoint for the agent with `usage: listen`.

### Control a running session

```bash
mas-ctl control attach SESSION
mas-ctl control steer SESSION --text "be brief" --after
```

`SESSION` is the id printed when the session starts. See [`mas-ctl control`](#mas-ctl-control).

## Global flags

These flags go before the subcommand:

```bash
mas-ctl [-v] [--env FILE] [--secrets-dir DIR] [--secret-store file|env] COMMAND …
```

| Flag | Default | Description |
| --- | --- | --- |
| `-v` / `--verbose` | off | Repeatable. `-v` adds session hints and internal logs (cache hits, summarization) and the host each model leaf sends its requests to. `-vv` also enables `--trace-engine` when tracing (`chat`, `run-mas`). |
| `--env FILE` | `.env` in the current directory and next to the manifest | Load this dotenv file. The file must exist. It holds non-secret last-minute overrides only (such as `MAS_LLM_*`; the stable form of each is in the spec, see [user-config.md](../user-config.md)); it is not exported into child processes and is never a place for API keys. |
| `--secrets-dir DIR` | workspace `secrets.dir`, else `$XDG_CONFIG_HOME/mas/secrets` | Directory of the file secret store. |
| `--secret-store file\|env` | workspace `secrets.store`, else `file` | Secret store. `env` is for development only (`MAS_SECRET_<NAME>` and `MAS_SECRET_<NAME>__<KEY>` variables). |

## secrets

Manage the secret store that `{secret: NAME}` references in manifests resolve against. See [secrets](../references/secrets.md). No subcommand prints a value.

```bash
mas-ctl [--secrets-dir DIR] secrets COMMAND …
```

| Command | What it does |
| --- | --- |
| `secrets init` | Create the secrets directory with mode `0700` and a `.gitignore` that ignores its contents. |
| `secrets set NAME [--key K]` | Write a secret. On a terminal the value is prompted for and hidden; otherwise it is read from stdin. It is never an argument. `--key` names one entry of a keyed secret (default `value`). |
| `secrets generate NAME... --type TYPE [--param KEY=VALUE ...] [--force]` | Write what the `secret_generator` plugin `TYPE` makes as each name (`ed25519-seed`: a base64 Ed25519 seed for an identity scheme's `key`; `random-bytes`: `--param bytes=N --param encoding=base64\|hex`, both required). `--type` is required; a third-party generator is used by naming it. A secret that exists is kept unless `--force`. The workspace `secrets.generate` list (`{name, type, params}` entries) does this for each missing name when a run builds its store. |
| `secrets list` | List file-store names with key and whether each one reads (`present`, `missing` or the refusal reason). The env store cannot be listed. |
| `secrets import-env FILE` | Import the known provider variables of a dotenv file (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `HF_TOKEN`, ...) and `MAS_SECRET_*` names into the file store; other variables are skipped and listed by name. It writes one secret per known variable. It does not export to the process. |
| `secrets migrate [--write] FILE...` | Rewrite the removed forms of YAML files: `api_key_env: NAME` (also `secret_env`, `password_env`, `embed_api_key_env`) becomes `api_key: {secret: <name>}`, and `env:NAME\|default` becomes the default. Without `--write` it only reports; with it, each file is rewritten and a `.bak` copy is kept. A variable that is not a secret, or an `env:NAME` with no default, is listed and the command exits non-zero. It never reads a variable: it prints the `mas-ctl secrets set` command for each secret. On a file named `config.yaml` that lacks a `secrets:` block it also adds the block with every value written out (`dir` set to the store in use today). `mas-lab init` offers the same rewrite for the files its config points at. See [Upgrading from v0.2](../references/secrets.md#upgrading-from-v02). |

```bash
echo KEY | mas-ctl secrets set openai
mas-ctl secrets list
```

## Outputs

| Destination | What | Enable |
| --- | --- | --- |
| stdout | The conversation (`You:` and `Agent:`) | Always, for `chat` and `run-mas`. |
| stderr | The exchange log: human-readable AGENT, LLM, TOOL, and GOV hops | `--trace` or `mas_ctl.trace`. |
| stderr | `note: LLM response served from cache` | `-v` (cache hits and other internals; not on by default). |
| `events.jsonl` | The machine run log | `--run-dir`, a Control, or the (deprecated) agent key. See [observability.md](observability.md). |

Stdout always stays the conversation. Color is off unless you pass `--trace-color`.

### Exchange-log precedence

The first match wins:

1. CLI flags (`--trace`, `--no-trace`, `--trace-color`, and so on).
2. Workspace `config.yaml`, key `mas_ctl:`.
3. User `$XDG_CONFIG_HOME/mas/config.yaml`, key `mas_ctl:`.
4. Built-in default: off until `--trace` or config enables it. Then it prints a summary with timestamps and no color.

## `mas-ctl chat [MANIFEST]`

`chat` runs an interactive or scripted single-agent session. `MANIFEST` defaults to `agent.yaml`, found in the current directory or the workspace.

```bash
mas-ctl chat agent.yaml -q "What is 2+2?"
mas-ctl chat agent.yaml -i -o overlays/tools.yaml --trace
```

### Session

| Flag | Default | Description |
| --- | --- | --- |
| `-p` / `--prompt TEXT` | none | First user turn. |
| `-q` / `--query TEXT` | none | Extra turn. Repeatable. |
| `-i` / `--interactive`, `-I` / `--no-interactive` | on in a terminal with no scripted turns | Open a multi-turn prompt. |
| `--single-turn` | off | Exit after the first agent reply. |

### Manifest and overlays

| Flag | Default | Description |
| --- | --- | --- |
| `-o` / `--overlay PATH` | none | Overlay YAML. Repeatable. |
| `--tool NAME` | none | Inline overlay: add a tool by name. |
| `--skill NAME` | none | Inline overlay: add a skill by name. |
| `--memory NAME` | none | Inline overlay: add a memory named `NAME` (in the prompt, with search and store tools). |
| `--set KEY=VALUE` | none | Inline overlay: set a `spec.context` value. |
| `--override PATH=VALUE` | none | Schema-backed session-tree patch. Applies last. |
| `--connect NAME=URI` | none | Shortcut for infra `usage: connect` rows. Expands to `--override infra:…`. `--bind` is the hidden old name. |
| `--pattern ID` | manifest | Design-pattern plugin id. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour: bundled name `local`, `prod` or `prod-hardened`, or a Flavour YAML path. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file to the session (repeatable). `SELECTOR` is `$all`, `$entry`, agent or group ids, or the same agent path as `--override` (`.mas.agent[id]` / `.mas.agent[*]`). See [control.md](../manifests/control.md). |
| `--events-sink ROW` | none | Send events to this infra Application row (adds it to `bind.events`). |
| `--infra-ref REF` | workspace or user | Infra bundle. Repeatable. Wins over `config.yaml`. Deployed A2A endpoints for this agent bind in-process for interrogation. |
| `--runtime-ref REF` | workspace or user | `RuntimeEngine` ref. Repeatable. |
| `--model ID` | `spec.models`, `MAS_CTL_MODEL`, or `MAS_LLM_MODEL` | Force the engine model for this run. |
| `--max-tokens N` | none sent | Alias of `--override '.agent.spec.models[*].max_tokens=N'`. Infra `generation.max_output_tokens` bounds it. See [Output-token limits](../manifests/agent.md#output-token-limits). |
| `--no-validate` | off | Skip schema checks for seeds and checkpoints. |

How the patching flags work:

- `--override` uses the same overlay merge engine as `-o`. Paths start at the session tree (`.mas`, `.infra`, `.agent`) so the target document is explicit.
- `.mas.agent[reviewer]` is Overlay `target.kind: Agent` plus `target.name`. It applies to `{id, ref}` rows and to inline specs. See [Agents in a MAS](overrides.md#agents-in-a-mas).
- CLI patches outrank file overlays.
- `--tool`, `--skill`, `--memory`, and `--set` remain supported.
- `--connect NAME=URI` writes the same Application and ToolServerRegistry fields as `--infra-ref` YAML. See [Connect](overrides.md#connect). `--bind` is the hidden old name.
- An overlay file can group assignments under `spec.overrides`. They run after that file's `spec.patch`, in list order. See the [overlay manifest](../manifests/overlay.md).

### Cache, stream, envelope

| Flag | Default | Description |
| --- | --- | --- |
| `--cache-read` / `--no-cache-read` | RuntimeEngine, false | Look up the cache before the LLM call. |
| `--cache-write` / `--no-cache-write` | RuntimeEngine, false | Persist the result after the LLM call. |
| `--cache-read-only` | off | Exclusive replay: answer from the cache only, never write, fail at once on an unrecorded prompt; needs no API key. `mas_ctl.cache: read-only` in `config.yaml` makes it the workspace default. |
| `--replay-run DIR` | none | Route as a recorded run did: restore the models its endpoints reported from its run folder, asking no endpoint (use with `--cache-read-only`). Refused when the route table now builds another version. |
| `--stream` / `--no-stream` | RuntimeEngine, false | Stream responses over SSE. |
| `--without-obs` | off | Disable the observability summand (`M_obs`) and event recording. |
| `--without-gov` | off | Disable the governance summand (`M_gov`) and HITL chokepoints. |

### Checkpoints and memory seed

| Flag | Default | Description |
| --- | --- | --- |
| `--memory-seed PATH` | none | Seed working and persistent memory. |
| `--checkpoint-dir PATH` | none | Directory for checkpoints. Giving it alone turns on disk checkpoints, even without a `checkpoint:` policy. `--save-checkpoint` without it saves to `.mas/checkpoints`. |
| `--load-checkpoint PATH` | none | Restore a checkpoint. |
| `--save-checkpoint` / `--no-save-checkpoint` | off | Save a checkpoint after each turn. |

### Live session control

These flags advertise a control endpoint so `mas-ctl control attach` can pause or steer a running session. They do not attach a `kind: Control` file; that is `--control` above.

| Flag | Default | Description |
| --- | --- | --- |
| `--control-dir PATH` | `$XDG_RUNTIME_DIR/mas-ctl`, else `/var/run/mas-ctl`, else a temp dir | Advertise control so `mas-ctl control attach` can find the session id. |
| `--no-control-dir` | off | Do not advertise a control endpoint. Pair of `--control-dir`, not of `--control`. `--no-control` is the same flag. |
| `--debug-script` | none | gdb-like script: `@file` or inline. Writes a Control that names the `gdb` governance plugin. |

### Exchange log

`chat` and `run-mas` share these flags. `tui` does not have them, because its curses UI has its own pane.

| Flag | Default when tracing | Description |
| --- | --- | --- |
| `--trace` / `--trace summary` | none | Print headers and timestamps. AGENT to USER text is untruncated. |
| `--trace full` / `--trace-full` | none | Dump full payloads (the legacy `--trace` behaviour). |
| `--trace-summary` | none | Alias for `--trace` and `--trace summary`. |
| `--no-trace` | none | Force it off, even if `config.yaml` sets `mas_ctl.trace`. |
| `--trace-timestamps` / `--no-trace-timestamps` | on | Show UTC time and elapsed time per exchange. |
| `--trace-color` / `--no-trace-color` | off | Use ANSI color. `--trace` never turns it on. |
| `--trace-engine` | off (on with `-vv`) | Print raw `InvokeEngineIo` and `EngineIoReturn` JSON. |

Set defaults in the workspace or user `config.yaml`:

```yaml
mas_ctl:
  trace: summary          # off | summary | full  (true = summary)
  # trace_timestamps: true
  # trace_color: false
  # trace_engine: false
```

Field reference: [config.yaml](../references/config.yaml.md#mas_ctl).

### Run folder and `events.jsonl` flags

`chat`, `run-mas`, `tui`, and `serve` share these flags. Details: [observability.md](observability.md).

| Flag | Default | Description |
| --- | --- | --- |
| `--run-dir DIR` | `mas_ctl.run_dir` in `config.yaml`, else none | Keep the run in a folder: `run.json`, `traces/events.jsonl`, `result.json`. The events go in the folder. |
| `--no-run-dir` | off | Keep no folder for this run, even when `mas_ctl.run_dir` names a pattern. |
| `--control NAME` | none | Attach a Control. A bare name picks one MAS Lab ships: `native`, `otel`, `native-otel`, `off` (observability), `with-hardened`, `openclaw`. |

Not deprecated: `--transport-observability` (manifest default) is the protocol capture overlay, e.g. `a2a=off` or `a2a.sdk_spans=true`, repeatable, and needs native or otel.

The old `--events`, `--no-events`, `--events-file`, `--events-stderr`, `--events-stdout` and `--events-format` flags are gone: use `--control native`, `otel`, `native-otel` or `off` for the plugin set, and `--run-dir` for the file.

### Interactive commands

Type these at the `You:` prompt. They are also listed in `mas-ctl chat --help`.

| Input | Description |
| --- | --- |
| `/quit`, `/exit`, `/q` | End the session. |
| `/reset` | Clear working memory and turn history. |
| `/steer TEXT` | Inject operator steering. |
| `/skills`, `/skill NAME` | List skills, or activate one. |
| `/backtrack [N] [TEXT]` | Restore the checkpoint N steps back (default 1), with an optional steering note. Needs `--checkpoint-dir`. |

With a Control that sets `hitl_on_tool`, interactive mode prompts SCHEDULE, BLOCK, or SKIP on stderr. Batch `-q` runs approve automatically unless the Control sets `hitl_mode: auto_deny`.

## `mas-ctl run-mas [MANIFEST]`

`run-mas` composes the MAS, materializes it, and opens a session on the entry agent. `MANIFEST` defaults to `mas.yaml`. A2A Application endpoints on in-process agents bind for interrogation: `usage: listen` on the entry agent, or on specialists that are not also `connect`. The conversation stays on stdin.

```bash
mas-ctl run-mas mas.yaml -q "Plan a trip from Celestia to Verdantia" --trace
```

| Flag | Default | Description |
| --- | --- | --- |
| `-p` / `--prompt TEXT` | none | First user turn. |
| `-q` / `--query TEXT` | none | Extra turn. Repeatable. |
| `-o` / `--overlay PATH` | none | Overlay YAML. Repeatable. |
| `--override PATH=VALUE` | none | Schema-backed MAS, infra, or flavour patch. Applies last. |
| `--connect NAME=URI` | none | Shortcut for infra `usage: connect` rows. Expands to `--override infra:…`. `--bind` is the hidden old name. |
| `-d` / `--deployment PATH` | workspace `mas_ctl.deployment` | Deployment manifest. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour: bundled name `local`, `prod` or `prod-hardened`, or a Flavour YAML path. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file to the session (repeatable). `SELECTOR` is `$all`, `$entry`, agent or group ids, or the same agent path as `--override` (`.mas.agent[id]` / `.mas.agent[*]`). See [control.md](../manifests/control.md). |
| `--events-sink ROW` | none | Send events to this infra Application row (adds it to `bind.events`). |
| `--infra-ref REF` | none | Infra bundle. Repeatable. |
| `--kernel ID` | `mas-runtime-py` | Runtime id. It is the only value today. |
| `-i` / `--interactive` | off | Open an interactive session. |
| `--auto-hitl` / `--no-auto-hitl` | auto-hitl on | Auto-resolve human-in-the-loop (HITL) gates in batch mode. `--no-auto-hitl` uses the OperatorConsole. |
| `--single-turn` | off | Exit after the first reply. |
| `--no-validate` | off | Skip manifest validation. |
| `--model ID` | `spec.models`, infra `models.defaults.llm`, `MAS_CTL_MODEL`, or `MAS_LLM_MODEL` | Force the engine model for every agent in this run. |
| `--seed N` | the model's own `seed` if set | One seed for every model call of this run. Sent where the provider takes one (OpenAI-style, Gemini, Mistral; Anthropic has none) and part of the LLM cache key, so a new seed is a new cache entry. |

`run-mas` also takes the `--trace*` flags above.

## `mas-ctl serve AGENT`

`serve` runs a dedicated, blocking A2A process (or another `agent_expose` target). It does not return until the listener stops.

It needs an Application endpoint named after the agent's `metadata.name`, with `usage: listen` or `[connect, listen]`. Declare it in workspace `infra_refs` or pass `--infra-ref`. It uses the same helper as `chat`, `tui`, and `run-mas` (`mas.ctl.session.exposure`).

```bash
mas-ctl serve agent.yaml --infra-ref infra/a2a-qa.yaml
```

The same without an infra file: `--listen NAME=a2a://host:port` is the shortcut for the
`usage: listen` Application row, the mirror of `--connect` (which connects to a remote peer).

```bash
mas-ctl serve agent.yaml --listen "qa-agent=a2a://127.0.0.1:9006"
```

| Flag | Default | Description |
| --- | --- | --- |
| `-o` / `--overlay PATH` | none | Overlay YAML. Repeatable. |
| `--override PATH=VALUE` | none | Schema-backed session-tree patch. Applies last. |
| `--connect NAME=URI` | none | Shortcut for infra `usage: connect` rows. Expands to `--override infra:…`. `--bind` is the hidden old name. |
| `--listen NAME=a2a://HOST:PORT` | none | Shortcut for the agent's own Application endpoint with `usage: listen`. Expands to `--override infra:…`. |
| `--infra-ref REF` | workspace or user | Infra bundle. It must include the agent's deployed Application endpoint. |
| `--cache-read-only` | off | Exclusive replay (see `chat`): answer from the cache only, no API key needed. |
| `--replay-run DIR` | none | Route as a recorded run did: restore the models its endpoints reported from its run folder, asking no endpoint (use with `--cache-read-only`). Refused when the route table now builds another version. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour: bundled name `local`, `prod` or `prod-hardened`, or a Flavour YAML path. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file to the session (repeatable). `SELECTOR` is `$all`, `$entry`, agent or group ids, or the same agent path as `--override` (`.mas.agent[id]` / `.mas.agent[*]`). See [control.md](../manifests/control.md). |
| `--events-sink ROW` | none | Send events to this infra Application row (adds it to `bind.events`). |
| `--transport-observability` | manifest | Protocol capture overlay, e.g. `a2a=off`. Repeatable. Needs native or otel. |
| `--control-dir PATH` | `$XDG_RUNTIME_DIR/mas-ctl`, else `/var/run/mas-ctl`, else a temp dir | Advertise control so `mas-ctl control attach` can find the A2A `contextId`. |
| `--no-control-dir` | off | Do not advertise a control endpoint. Pair of `--control-dir`, not of `--control`. `--no-control` is the same flag. |

`serve` also takes `--transport-observability`.

## `mas-ctl tui [MANIFEST]`

`tui` opens a curses UI. It uses the same bootstrap as `chat`: overlays, infra, HITL, and `--control`. Deployed A2A endpoints for the in-process agent bind for interrogation. It has no `--trace`, because the TUI renders exchanges itself. Guide: [ctl/tui.md](../ctl/tui.md).

| Flag | Default | Description |
| --- | --- | --- |
| `-o` / `--overlay PATH` | none | Overlay YAML. Repeatable. |
| `--override PATH=VALUE` | none | Schema-backed session-tree patch. Applies last. |
| `--connect NAME=URI` | none | Shortcut for infra `usage: connect` rows. Expands to `--override infra:…`. `--bind` is the hidden old name. |
| `--pattern ID` | manifest | Design-pattern plugin id. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour: bundled name `local`, `prod` or `prod-hardened`, or a Flavour YAML path. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file to the session (repeatable). `SELECTOR` is `$all`, `$entry`, agent or group ids, or the same agent path as `--override` (`.mas.agent[id]` / `.mas.agent[*]`). See [control.md](../manifests/control.md). |
| `--events-sink ROW` | none | Send events to this infra Application row (adds it to `bind.events`). |
| `--single-turn` | off | Exit after the first reply. |
| `--memory-seed PATH` | none | Memory seed. |
| `--infra-ref` / `--infra REF` | none | Infra bundle. Repeatable. |
| `--runtime-ref REF` | none | `RuntimeEngine` ref. Repeatable. |
| `--no-validate` | off | Skip schema checks. |
| `--model ID` | `spec.models`, `MAS_CTL_MODEL`, or `MAS_LLM_MODEL` | Force the engine model. |
| `--max-tokens N` | none sent | Alias of `--override '.agent.spec.models[*].max_tokens=N'`. |

`tui` also takes `--control` and `--run-dir`.

## Other commands

| Command | Purpose | Typical flags |
| --- | --- | --- |
| `mas-ctl validate PATH …` | Schema-check manifests. Reports `locked` / `unlocked` / `updated-upstream` for remote skills. | `-k/--kind`, `--strict/--no-strict`, `--no-validate`, `--resolve-refs/--no-resolve-refs`, `-o/--overlay`, `--check-updates`, `--offline`, `--infra-ref` |
| `mas-ctl library ls` | List artifacts a library offers. | `--infra-ref`, `--source`, `--kind`, `--query`, `--offline` |
| `mas-ctl library pull REF…` | Download into the cache and write `mas.lock.yaml`. | `--infra-ref`, `--all`, `--kind`, `--offline` |
| `mas-ctl library update [REF…]` | Re-resolve latest/ranges and rewrite the lock. | `--infra-ref`, `--dry-run` |
| `mas-ctl library outdated` | Exit 1 when upstream moved. | `--infra-ref` |
| `mas-ctl library show REF` | Print metadata, files, digest, and trust flags. | `--infra-ref` |
| `mas-ctl identity list [MANIFEST]` | List the `Identity` records, their scheme, the names of their secret params, and which agents use them, then the `Authorization` policies (id, provider, users). Never a value. See [Identity](#identity). | `--flavour`, `--infra-ref`, `--override`, `--middleware`, `--control`, `--json` |
| `mas-ctl identity check [MANIFEST]` | Preflight: schemes installed, params valid, secrets set, gate requirements well formed and readable. Exit 1 with each problem and its fix. | as `list`, plus `--require-gate` |
| `mas-ctl identity describe RECORD [MANIFEST]` | Print the `facts` of the public view of each identity of the record's wallet, as the agent's own tools show them (no attestation, no advertisement, never a proof). | as `list` |
| `mas-ctl schemas` | List registered schema kinds. | none |
| `mas-ctl compile MANIFEST` | Print the resolved Agent or MAS spec after overlays and defaults. See [compile.md](compile.md). | `-o/--overlay`, `--control`, `--flavour`, `--override`, `-O/--output`, `--layout auto\|tree\|bundle`, `--no-defaults`, `--no-validate`, `--no-header` |
| `mas-ctl compose MANIFEST` | Print the effective bind and placement plan. | `-d/--deployment`, `-o/--overlay`, `--override`, `--connect`, `--infra-ref`, `--runtime-ref`, `--kernel`, `-O/--output`, `--no-validate` |
| `mas-ctl plan MANIFEST` | Print the placement plan only. | `-d/--deployment`, `--kernel`, `--no-validate` |
| `mas-ctl flavour list` | List flavour manifests from installed libraries. Deprecated: it prints a warning on stderr; pass `--flavour PATH`, or a bundled name (`local`, `prod`, `prod-hardened`). | none |
| `mas-ctl infra list` | List installed infra refs. Alias: `mas-ctl list-bundles`. | `-v`, `--type KIND` |
| `mas-ctl infra show REF` | Print one catalog ref: connection and/or pipeline (with params). | `--connections`, `--pipeline`, `--json` |
| `mas-ctl infra resolved [MANIFEST]` | Print the pipeline a session wraps (same wrap as chat / run-mas). | `--infra-ref`, `--runtime-ref`, `--override`, `--middleware`, `--flavour`, `--control`, `--type llm\|tool\|agents`, `--connections`, `--pipeline`, `--json` |
| `mas-ctl list-bundles` | List infra bundles from installed libraries. | `-v` |
| `mas-ctl registry list`, `registry query PREFIX` | List registered runtime machines, ctl registries, and schema kinds. | `query`: `-l/--layer`, `--json` |
| `mas-ctl plugin list`, `doctor [MANIFEST …]`, `enable URN` | Show plugin availability from `library.yaml` `plugins:`. `enable` installs the missing extra. | `list`: `--type`, `--json`. `doctor`: `--json`. `enable`: `--dry-run`. |
| `mas-ctl checkpoint list DIR` | List checkpoint files. | none |
| `mas-ctl checkpoint show PATH` | Print one checkpoint as JSON. | none |
| `mas-ctl checkpoint fork PATH` | Create a new v2 checkpoint branch. The source file stays untouched. | `--output-dir`, `--session-id` |
| `mas-ctl checkpoint resume PATH` | Resume from a checkpoint, using its embedded manifest or the CLI chat setup. | none |
| `mas-ctl trace dump PATH` | Print a stored trace as the plain JSONL that was written. See [Traces](../references/traces.md). | `-o/--output`, `-f/--follow` (keep reading while a run writes), `--from-now` |
| `mas-ctl trace judge PATH` | Say whether a run is one the table allows, offline: exit 0 when consistent, 1 when not, 2 when it cannot be judged. See [Trust](../references/trust.md). | `--machine`, `--map FILE` (a run of another harness: which events are inputs and outputs), `--sha256` (the digest the table must have), `--force` |

### `mas-ctl identity`

Look at the identities a session would use, resolved the way `mas-ctl chat` and `run-mas` resolve them: the infra refs,
the Flavour and its Controls, then the bind. Nothing it prints is a secret: not a value, and not the reference to one.

```bash
mas-ctl identity list mas.yaml --flavour flavours/gated.yaml --infra-ref infra/identity.yaml
mas-ctl identity check mas.yaml --flavour flavours/gated.yaml --infra-ref infra/identity.yaml --require-gate
mas-ctl identity describe desk-badge mas.yaml --infra-ref infra/identity.yaml
```

`check` exits 1 when a scheme is not installed, a param is invalid (a plain value in a secret slot is
`$.key: secret_ref`), a secret is not set, a gate requirement is malformed, names a record the agent does not hold, or
reads facts from a scheme that has no `describe`. An agent that holds a record but has no `identity-gate` in its governance
is a warning, and an error with `--require-gate`. See [Identity](../references/identity.md).

### `mas-ctl service`

`mas-ctl service list [OUTPUT_DIR]` shows the services a run recorded under its output folder: a process (pid, running or
gone), a compose project, and the run that started it. `mas-ctl service reap [OUTPUT_DIR] [NAMES…] [--force]` stops what
a run that is gone left behind; `--force` also stops services of a run still going. A run stops its own services when
it ends, on a signal or an error; this is for a run that was killed. See [Environment](../manifests/environment.md).

### `mas-ctl control`

`control` attaches to a running `chat` or `serve` session by its session id. The session id is the A2A `contextId`, printed when the session starts.

```bash
mas-ctl control attach SESSION                 # print inspect() view
mas-ctl control pause SESSION
mas-ctl control steer SESSION --text "be brief" --after
mas-ctl control SESSION pause persist --auto-stop   # chained verbs (script form)
```

| Part | Description |
| --- | --- |
| `-d` / `--directory DIR` | Goes before the verb. Default: `$MAS_CONTROL_DIR`, else `$XDG_RUNTIME_DIR/mas-ctl`, else `/var/run/mas-ctl`, else a temp dir. |
| `attach`, `inspect` | Print the session view. |
| `pause [--reason]`, `resume` | Pause or unpause a live session. |
| `snapshot [--label] [--auto-stop]` | Snapshot the session. It needs a stopped session, or pass `--auto-stop` to pause first. |
| `persist [--snapshot-id] [--label] [--auto-stop]` | Same stop rule as `snapshot`. Writes a checkpoint file for `mas-ctl chat --load-checkpoint`. |
| `steer --text TEXT [--replace \| --after] [--at tail\|head\|N]` | By default, preempt the current generation. `--replace` discards streamed tokens. `--after` (alias `--enqueue`) waits for the current generation. |
| `checkpoints` | List the session's checkpoints. |
| `script SESSION [VERBS…]` | Run the same verbs as a chain, with `-e/--eval TEXT` (repeatable), `-f/--file FILE`, or `--data @file`. All are equivalent. `mas-ctl control SESSION VERBS…` is shorthand for `script`. |
