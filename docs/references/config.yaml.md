<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# `config.yaml` reference

`config.yaml` sets workspace and user defaults for **`mas-ctl`** and **`mas-lab`**. A *workspace* is the project folder where you run the CLIs. The schema is [`docs/schemas/config.schema.yaml`](../schemas/config.schema.yaml). It sets `additionalProperties: false` on the workspace file, so unknown keys fail validation.

Example: a minimal workspace file.

```yaml
mas_ctl:
  flavour: local
  env: .env
  trace: summary
```

**Secrets never belong in this file or in the dotenv file `mas_ctl.env` names.** Put API keys in the secret store (`mas-ctl secrets set`). Infra manifests hold a SecretRef (`{secret: openai}`), never a value. `mas_ctl.env` is only the dotenv overlay for non-secret scheduler keys (`MAS_LLM_*`).

Paths and XDG layout: [user-config.md](../user-config.md). CLI flags that override these keys: [mas-ctl.md](../cli/mas-ctl.md).

---

## Which file is loaded

| File | Role |
|------|------|
| `<project>/config.yaml` | Workspace. The CLI walks up from the current directory, or uses `MAS_WORKSPACE_ROOT`. |
| `$XDG_CONFIG_HOME/mas/config.yaml` | User fallback. `mas-lab init` writes it. |

`mas-lab init` writes the [init template](https://github.com/ioc-project/mas-lab/blob/main/lab/components/core/src/mas/lab/templates/init/config.yaml): a minimal active setup at the top, then every other option commented out with its default. Uncomment a line to change it.

Canonical samples:

- [`library-samples/sample-workspace/config.yaml`](https://github.com/ioc-project/mas-lab/blob/main/library-samples/sample-workspace/config.yaml)
- Tutorials 1–3 under `docs/tutorials/*/config.yaml` (Tutorial 0 ships `config.*example.yaml` user-file samples)
- Init template: [`lab/components/core/src/mas/lab/templates/init/config.yaml`](https://github.com/ioc-project/mas-lab/blob/main/lab/components/core/src/mas/lab/templates/init/config.yaml)

### `mas_ctl` merge (exchange log and friends)

The `mas_ctl.trace*` keys, and the rest of the `mas_ctl` map used by chat and run-mas, merge in this order (first wins):

1. CLI flags
2. Workspace `config.yaml`
3. User `$XDG_CONFIG_HOME/mas/config.yaml`
4. Built-ins. `trace` is off unless set. When on, it shows a summary with timestamps and no color.

---

## Top-level keys (workspace schema)

| Key | Type | Purpose |
|-----|------|---------|
| `mas_ctl` | object | Defaults for `mas-ctl chat` / `run-mas` / validate |
| `mas_lab` | object | Defaults for `mas-lab` benchmark / demo |
| `infra_refs` | string or list | Infra bundles, merged left to right. An *infra bundle* says where things are (LLM endpoint, tool servers). Env `MAS_INFRA_REFS` (comma- or space-separated) replaces this list without editing the file. CLI `--infra-ref` still wins. The inline `infra` block below is merged after these files. |
| `runtime_refs` | string or list | `RuntimeEngine` refs. Omit for package defaults. Env `MAS_RUNTIME_REFS` (comma- or space-separated) replaces this list. Per-run override: `--runtime-ref`. The inline `runtime` block is merged after these files. |
| `middleware` | string or list | Optional middleware bundle refs. |
| `runtime` | object | A RuntimeEngine written inline: the same body as `spec` of a `kind: RuntimeEngine` file (for example `isolation: process`). Merged after the `runtime_refs` files and before `--runtime-ref`. Override: `--override workspace:runtime.isolation=process`. |
| `infra` | object | Infra rows written inline: the same properties as `spec` of an infra bundle (`providers`, `endpoints`, `tool_servers`, `stores`, `identities`, `policies`, `hooks`, `pipeline`, `models`). Merged after the `infra_refs` files; a CLI `--infra-ref` still wins. No `includes`, `entries`, `proxy`, `server` or `runtime_engine` here. A password is `{secret: NAME}`. Override: `--override workspace:infra.stores.neo4j.uri=bolt://host:7687`. |
| `manifest_libraries` | list of paths | Extra library search folders: a library root or a parent of sibling library folders, same scan as `lab.libraries` / `MAS_LIBRARY_PATHS` (name = directory stem). A legacy name→path map is flattened to its paths. |
| `aliases` | map | Runtime plugin alias to canonical URN |
| `defaults` | object | Overrides for runtime `defaults.yaml` (`model`, `design_pattern`, `context_manager`, `assembler`) |
| `paths` | object | `labs_dir`, `cache_dir`, `runs_dir` (else XDG / `MAS_*`) |
| `traces` | object | How trace files are stored: `compression` (`zstd`, the default, or `none`) zstd `level` (default 3), and `max_bytes` (a cap on one run's trace file on disk; unset, the default, is no cap; see [traces.md](traces.md)). `events.jsonl` keeps its name; readers open both forms. Print one as plain JSONL, even while a run writes it, with `mas-ctl trace dump -f FILE` (or `mas-lab trace dump`). Compress files already on disk with `mas-lab trace compress`. |

---

## `runtime` and `infra`: inline layers

`config.yaml` is the root of the configuration. A RuntimeEngine or some infra rows can be written in it, with no extra file, and every value can be changed by path with `--override workspace:...` (or `config:...`).

```yaml
runtime:
  isolation: process     # same as spec.isolation of a RuntimeEngine
infra:
  stores:
    neo4j:
      uri: bolt://localhost:7687
      user: neo4j
      password: {secret: neo4j-password}   # never the value
```

Order, last wins: the `runtime_refs` (or `infra_refs`) files, then the inline block, then the command line (`--runtime-ref`, `--infra-ref`). A config without these keys behaves as before.

---

## `mas_ctl`

| Key | Type | Default | Purpose |
|-----|------|---------|---------|
| `flavour` | string | `local` | Flavour a session runs when `--flavour` is not given (`--flavour` wins). A *flavour* is the glue that links the logic spec to the infra (its `bind`): a bundled name or a Flavour YAML path. |
| `env` | string | `.env` | Gitignored dotenv filename relative to the workspace, read first; `.env` next to the working directory stays the fallback. Non-secret `MAS_LLM_*` keys only. Secrets are the file store. |
| `deployment` | string | none | Deployment manifest path, relative to the workspace |
| `runtime_id` | string | none | Runtime id override |
| `runtime_profile` | string | none | Path to a runtime-profile manifest |
| `cache` | `read-only` | not set | `read-only` answers from the recorded answers only: no model call, no cache write, no API key, like `--cache-read-only`. Not set: call the model, replaying a recorded answer first. `--cache-write` on the command line overrides it. |
| `drain_timeout` | number | unset (no limit) | `run-mas`: seconds the run waits for its agents' inboxes to empty after the answer, and a request waits for a busy agent's turn. Past it the run fails with `inbox did not drain`. A lab run uses `executor.drain_timeout` instead. |
| `run_dir` | string pattern | unset (no run folder) | Keep every `chat`, `tui`, `serve` and `run-mas` run in its own folder (`run.json`, `traces/events.jsonl`, `result.json`). Placeholders: `{name}` (`metadata.name` of the agent or MAS, else the command name), `{date}` (`YYYY-MM-DD`), `{time}` (`HHMMSS`, UTC), `{id}` (eight random hex characters). A relative pattern is relative to the folder of the config file that holds it. A folder that already holds a run is an error, so a pattern needs `{time}` or `{id}`. `--run-dir DIR` wins; `--no-run-dir` turns it off for one run. Unset: no folder, events go to `traces/events.jsonl` next to the manifest. See [Keep a run in a folder](../cli/observability.md#keep-a-run-in-a-folder). |
| `trace` | `off` · `summary` · `full` or bool | `off` | Human exchange log on **stderr**. `true` means `summary`. `full` dumps payloads. Color is **not** implied. |
| `trace_timestamps` | bool | `true` when tracing | UTC time and elapsed time on each exchange |
| `trace_color` | bool | `false` | ANSI color. Opt-in. Same as `--trace-color`. |
| `trace_engine` | bool | `false` | Raw engine I/O JSON. Same as `--trace-engine` or `-vv`. |
| `archive.enabled` | bool | `false` | Persist the conversation archive next to `events.jsonl`. Must stay false unless you opt in — a path or an events file does not turn it on. |
| `archive.dir_name` | string | `archive` | Folder name colocated with `events.jsonl` when enabled. |
| `archive.memory_watermark_bytes` | int | `67108864` | RAM cache cap after chunks are on disk. `0` = keep payloads in RAM. |
| `archive.max_bytes` | int | unset (no cap) | Cap on the archive folder on disk, an integer >= 1. A chunk that would take the folder past it is not written and stays in memory; chunks already written stay, one warning is logged, a `limit_applied` event is recorded for each chunk refused, the run goes on (see `archive.on_overflow`). |
| `archive.on_overflow` | `trim` · `error` | `trim` | What a chunk refused by `archive.max_bytes` does: `trim` keeps it in memory and records a `limit_applied` event; `error` stops with an `ArchiveFull` error that names the limit and the sizes. |

```yaml
mas_ctl:
  flavour: local
  env: .env
  trace: summary          # off | summary | full
  # run_dir: runs/{date}-{time}-{name}   # one folder per run; unset keeps none
  # trace_timestamps: true
  # trace_color: false    # never implied by trace: summary
  # trace_engine: false
  # archive:
  #   enabled: false
  #   dir_name: archive
  #   memory_watermark_bytes: 67108864
  #   max_bytes: 1073741824   # no cap when unset
```

On the CLI, `--trace` is the one-shot form of `trace: summary`. `--trace full` is `trace: full`. `--no-trace` disables a config default.

The exchange log is for humans. Tools read `events.jsonl` and `mas-lab telemetry` instead. See [mas-ctl.md](../cli/mas-ctl.md#exchange-log) and [observability.md](../cli/observability.md).

---

## `mas_lab`

| Key | Type | Default | Purpose |
|-----|------|---------|---------|
| `benchmark_flavour` | string | none | Flavour for `mas-lab benchmark run` when neither `--flavour` nor the experiment's `default_flavour` names one. Omitted: `local`. |
| `benchmark.clean_stale_outputs` | bool | `false` | Drop output folders for scenarios no longer in `experiment.yaml` |
| `benchmark.clean_stale_trace_cache` | bool | `true` | When cleaning stale outputs, also drop unused trace-cache entries. The trace cache stores completed run traces. |
| `labs_search_paths` | string or list | none | Dirs (relative to the config file, or absolute) scanned for `*.lab` folders. An entry may itself be a `*.lab` directory. When this key is present (including an empty list), it is the exclusive lab catalog — installed packages and cwd-walk of the mas-lab checkout stay out. When the key is omitted, those sources stay additive. Not `paths.labs_dir` (benchmark output). `POST /api/scopes` writes a new `{name}.lab` to the first entry. |

---

## `defaults`

| Key | Purpose |
|-----|---------|
| `model` | Fill-in for any remaining Agent, MAS, or experiment `any` after `experiment.models`. Not written into committed specs. |
| `design_pattern` | Default plugin id for `spec.design_pattern` |
| `context_manager` | Default plugin id for `spec.context_manager` |
| `assembler` | Default plugin id for `spec.assembler` |

See [runtime/docs/agent-defaults.md](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/agent-defaults.md).

---

## `paths`

| Key | Purpose |
|-----|---------|
| `labs_dir` | Benchmark run output root |
| `cache_dir` | Cache root (trace cache defaults to `<cache_dir>/traces` when set) |
| `runs_dir` | Agent session run folders |
| `archive_dir` | Folder used only when `mas_ctl.archive.enabled` is true. Setting the path does not persist. Relative to the app root. |

Env overrides: [user-config.md](../user-config.md). Relative paths resolve from **the directory of the config file that declared them**.

---

Put OTel (OpenTelemetry) settings, governance, design patterns, and system tools in agent YAML, not here.

---

## User-file extras (`mas-lab init` / Tutorial 0)

`$XDG_CONFIG_HOME/mas/config.yaml` is a hybrid. It may include the workspace keys above **and** these fields used by user-config loading. They are in `config.schema.yaml` too, so one schema checks both files.

| Key | Purpose |
|-----|---------|
| `apiVersion` / `kind` | `mas.config/v1` / `UserConfig` header in the Tutorial 0 example |
| `default_infra` | Infra used when no `--infra-ref` or workspace `infra_refs` is set |
| `default_runtime` | Default `RuntimeEngine` when no `--runtime-ref` or `runtime_refs` is set |
| `default_pipeline` | Middleware refs (for example `standard:llm-cache`) used when the workspace lists no `middleware`. Same rule as `default_infra`. |
| `cache_dir` | Top-level alias for `paths.cache_dir` |
| `runs_dir` / `labs_dir` | Top-level aliases for `paths.runs_dir` / `paths.labs_dir` |

Example: [`docs/tutorials/00-environment-setup/config.example.yaml`](../tutorials/00-environment-setup/config.example.yaml).

---

## Example (workspace)

```yaml
mas_ctl:
  flavour: local
  env: .env
  trace: summary

mas_lab:
  benchmark_flavour: local-benchmark

# infra_refs:
#   - standard:openai

```

Offline CI pairs `standard:openai` with `tests/fixtures/llm-cache/ci-replay.yaml` through `--infra-ref`. The YAML still holds no secrets.

---

## See also

- [User configuration](../user-config.md): paths and XDG layout.
- [`mas-ctl` reference](../cli/mas-ctl.md)
- [Compiled defaults](defaults.md)
- [Schema index](schemas.md)
- [Tutorial 0: environment setup](../tutorials/00-environment-setup/README.md)
