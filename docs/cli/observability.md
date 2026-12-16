<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# CLI observability

This page explains how to record what a run did. It covers the `events.jsonl` run log, the exchange log, and the flags and manifest settings that control them. Read it before you check an experiment result. Part of [References → CLI](../references/index.md#cli). How `events.jsonl` is stored (zstd, `traces:` in `config.yaml`) and how to read or compress it: [Trace files](../references/traces.md). Topic index: [command line](index.md).

Terms: a *manifest* is a YAML file that declares an agent or a MAS. An *overlay* is a small YAML file merged on top of a manifest. A *session* is one conversation with an agent. See the [glossary](../glossary.md).

## The three commands most people run

```bash
mas-ctl chat agent.yaml --events -q "hello"                 # writes traces/events.jsonl
mas-ctl chat agent.yaml -i --trace                          # prints a readable AGENT/LLM/TOOL exchange on stderr
mas-lab telemetry show traces/events.jsonl --filter tool_call   # summarises tool calls from the log
```

These flags apply to `mas-ctl chat`, `mas-ctl tui`, `mas-ctl serve`, `mas-ctl run-mas`, and, for benchmarks, `mas-lab benchmark run`. The `--trace*` flags do not exist on `tui`.

Flag tables: [mas-ctl.md](mas-ctl.md). `config.yaml` keys: [config.yaml reference](../references/config.yaml.md).

## Three outputs

| Output | What it is | Main reader |
| --- | --- | --- |
| `events.jsonl` | Machine-readable run log. One JSON object per line. | Pipeline steps (`extract_trace_stats`, `eval_mce`), `mas-lab telemetry`, plots |
| Exchange log | Human-readable AGENT, LLM, and TOOL transcript on stderr. | You, while debugging (`mas-ctl chat --trace`) |
| OTel spans | OpenTelemetry export. An optional second sink. | External collectors (`--events-format otel`) |

In experiments, check structural claims in `events.jsonl`, never in the exchange log. Structural claims are, for example, that governance fired, tool counts, or that a human-in-the-loop (HITL) gate triggered.

## Turn on the event log

Native `events.jsonl` is recorded by default unless a Control named the
observability list (including `[]`) or leftover agent `spec.observability`
named plugins. `--no-events` turns recording off.
Leftover Flavour `observability` is unread. Leftover Agent `spec.observability`
still applies when no matching Control names that list. Flavour `bind.events`
(or `--events-sink ROW`) names infra rows to send events to; each row adds its
plugin to the selection.

Pick one of three ways to choose a sink other than that default.

### Option 1: set it in a Control

Observability constrains a run, so it lives in a [Control](../manifests/control.md) a
Flavour attaches. The setting persists across runs.

```yaml
# control.yaml
apiVersion: control/v1
kind: Control
metadata: {name: events}
spec:
  observability:
    - mas.observability.native:
        path: traces/events.jsonl
```

```yaml
# flavour.yaml
apiVersion: flavour/v1
kind: Flavour
metadata: {name: traced}
spec:
  control:
    - ref: ./control.yaml
```

```bash
mas-ctl chat agent.yaml --flavour flavour.yaml
```

The agent and MAS `spec.observability` key is deprecated and still applied when no matching Control names that list.

### Option 2: use the observability Control

Use this for experiments. `--control` on this Control turns on native events.

```bash
mas-ctl chat agent.yaml --control native
mas-ctl run-mas mas.yaml --control native
```

MAS Lab ships these Controls, so a bare name is enough. A file with that name in the working folder wins over the shipped one.

| Name | Plugins | Replaces |
| --- | --- | --- |
| `native` | native `traces/events.jsonl` | `--events` |
| `otel` | OpenTelemetry spans | `--events-format otel` |
| `native-otel` | both | `--events-format both` |
| `off` | none, nothing is recorded | `--no-events` |

`with-hardened` and `openclaw` are also shipped. The full file is `pkg://mas.library.standard/controls/NAME.yaml` (for example `observability-native.yaml`); an unknown name lists the bundled names in its error.


### Option 3: pass flags for one session (deprecated)

The `--events*` flags below still work and print a warning on stderr that names what replaces them: a bundled Control for the plugin set (`--control native`, `otel`, `native-otel`, `off`), `--run-dir` for the file. `--events-sink` is not deprecated.

These flags work on `chat`, `tui`, `serve`, and `run-mas`. They override the manifest for that session.

| Flag | Default | Description |
| --- | --- | --- |
| `--events` / `--no-events` | native on when the agent declares none | `--no-events` turns recording off. `--events` keeps the agent's plugins, or records native when the agent declares none. |
| `--events-file PATH` | `traces/events.jsonl` under the run directory | Write the native JSONL log here. Adds `native` to the plugin set when it is not in it; never replaces a plugin. |
| `--events-stderr` | off | Also stream JSONL records on stderr. Stdout stays the conversation. `--events-stdout` is a legacy alias. Adds `native` when it is not in the plugin set; never replaces a plugin. |
| `--events-format FORMAT` | manifest | `native`, `otel`, and `both` replace the plugin set. `boundary` is the transform chain only. |
| `--transport-observability` | manifest | Protocol capture overlay, e.g. `a2a=off`. Repeatable. Needs native or otel. |

On a silent agent, `--events` records native events for one run. For benchmarks, use the overlay or the manifest when you want every scenario to see the same settings. `--events` on an agent that already declares plugins keeps those plugins.

```bash
mas-ctl chat agent.yaml -i \
  --events \
  --events-file logs/events.jsonl \
  --events-format native
```

### Which setting does what

| Goal | Manifest | Overlay | CLI |
| --- | --- | --- | --- |
| Native `events.jsonl` | Control `observability` | Control `observability-native.yaml` | `--events` |
| Custom path | `events_file:` | Patch `events_file` | `--run-dir DIR` |
| Stream JSONL to terminal | none | none | `tail -f DIR/traces/events.jsonl` with `--run-dir DIR` |
| Boundary and native | `format: both` | none | `--events-format both` |
| OTel spans in file | `format: otel` | none | `--events-format otel` |

## Read the exchange log

The exchange log is a pretty-printed view of structured `ExchangeRecord` hops. It goes to stderr for `mas-ctl chat` and `run-mas`. Stdout stays the conversation.

`--trace` prints a compact summary. `--trace full` also prints the payloads.

```bash
mas-ctl chat agent.yaml -i --trace
mas-ctl chat agent.yaml -i --trace full
mas-ctl chat agent.yaml -i --trace --trace-color
```

Headers show the raw hop, for example `TOOL[activate_skill]`. When the tool advertises `spec.semantics` or `list_tools().semantics`, the header adds an interpretation, such as `SKILL[answer-formatting]` or `MEMORY[write]`. The model id is the one the engine resolved (`spec.models`, `--model`). It is never a label-only fallback.

Full flag and `config.yaml` tables: [mas-ctl.md](mas-ctl.md#exchange-log) and [config.yaml `mas_ctl`](../references/config.yaml.md#mas_ctl).

## `events.jsonl` record shape

Each line is one record. Common `kind` values (native format):

| Kind | Meaning |
| --- | --- |
| `execution_start`, `execution_end` | Run lifecycle. |
| `llm_call_start`, `llm_call_end` | Model call. `_start` is the request (`model`, `messages`, offered `tools`, `max_tokens`). `_end` is the return (`output`, `finish_reason`, `tokens_used`, `tool_calls` when the model asked for tools, `max_tokens` when a different cap was sent). |
| `context_assembled` | Prompt snapshot for that call. `tools` is the same function-name list. |
| `tool_call_start`, `tool_call_end` | Tool call. |
| `governance_event`, `governance_policy` | Policy and budget hooks. |
| `routing`, `routing_result` | Delegation between agents in a MAS. |
| `contract_call_start`, `contract_call_end` | Runtime wrapper around one engine call. |

`contract_call_*` is the wrapper around one engine call and has its own
`call_id`. The inner `llm_call_*` or `tool_call_*` keeps its `call_id` and has
the same `parent_call_id` as the wrapper, so a span store keyed on `call_id`
never merges the two.

After a benchmark, logs live at:

```text
<output_dir>/<scenario>/item<N>/r<N>/traces/events.jsonl
```

With the trace cache on, the path can be a link to a shared copy. Pipeline steps resolve the link for you.

## Keep a run in a folder

By default a standalone run (`chat`, `tui`, `serve`, `run-mas`) writes `traces/events.jsonl` next to the manifest. Nothing says which run it was, and the next run writes to the same place. Give the run a folder instead.

**One run, on the command line:**

```bash
mas-ctl run-mas mas.yaml -q "hello" --run-dir runs/first
mas-ctl chat agent.yaml -p "hello" --run-dir runs/second
```

**Every run, in `config.yaml`:** `mas_ctl.run_dir` is a pattern, so each run gets its own folder.

```yaml
# config.yaml (workspace), or $XDG_CONFIG_HOME/mas/config.yaml for all your workspaces
mas_ctl:
  run_dir: runs/{date}-{time}-{name}
```

| Placeholder | Is |
| --- | --- |
| `{name}` | `metadata.name` of the agent or MAS you run (`triage`, `support-desk`); the command name (`chat`) for an agent built from flags |
| `{date}` | `YYYY-MM-DD` |
| `{time}` | `HHMMSS`, UTC |
| `{id}` | eight random hex characters |

```bash
mas-ctl run-mas mas.yaml -q "hello"      # runs/2026-12-16-091500-support-desk/
mas-ctl chat agent.yaml -p "hello"       # runs/2026-12-16-091503-triage/
```

- A relative pattern is relative to the folder of the config file that holds it. An absolute pattern is used as it is.
- The workspace `config.yaml` wins over the user one, and `--run-dir DIR` wins over both. `--no-run-dir` keeps no folder for one run.
- A folder that already holds a run is an error and nothing is overwritten. Put `{time}` or `{id}` in the pattern. `{id}` is the safe one when two runs can start in the same second.
- An unknown placeholder, such as `{agent}`, is an error that lists the valid ones.
- Without `mas_ctl.run_dir` and without `--run-dir`, nothing changes: no folder, and the events go next to the manifest as before.

The folder holds the same files a lab run keeps:

| File | When | What it holds |
| --- | --- | --- |
| `run.json` | when the agents are built | What ran: the manifest, the overlays, the paths of the overrides (not their values), the prompts, the Flavour, `--model`, the seed, the MAS Lab version and commit, and `model_data`. |
| `traces/events.jsonl` | while it runs | The event log. It is always in the folder, unless the deprecated `--events-file PATH` names another place. |
| `result.json` | when it ends | `status` (`ok` or `error`), `exit_code`, `elapsed_ms`, `executed_at`. |

`model_data` is what the run decided its prompt-cache markers on, for each agent and model row: the facts of the model, the data version, the markers and who decided them. See [the facts a run decided on](../manifests/llm-model-catalog.md#the-facts-a-run-decided-on). You open one folder to see them; you do not search for them.

`--run-dir` and `--no-run-dir` are the same flags on `chat`, `tui`, `serve` and `run-mas`, with the same files. `mas-lab telemetry show runs/first/traces/events.jsonl` reads the log as before. The key is listed in the [`config.yaml` reference](../references/config.yaml.md#mas_ctl).

## Inspect a finished run

```bash
mas-lab telemetry show     path/to/traces/events.jsonl               # summary; add --filter tool_call
mas-lab telemetry convert  path/to/traces/events.jsonl -o spans.jsonl --app-name my-mas
mas-lab telemetry push     spans.jsonl --endpoint http://localhost:4318
```

`show` summarises the log. The summary ends with the maximum peak memory and CPU time of the run (from its `sys_stats` record: `rss_peak_mb`, `cpu_s`, `children_rss_peak_mb`, `children_cpu_s`) and a line when the trace was cut at `traces.max_bytes`. `convert` writes OpenTelemetry spans. `push` sends spans to a collector.

## Benchmarks

`mas-lab benchmark run experiment.yaml` does not take `--events`. Set observability in one of these places:

1. The flavour (`experiment.yaml`, instrumentation preset).
2. Overlays on scenarios, or on the whole experiment with `-x`.
3. Defaults in the MAS manifest.

The level hooks in `experiment.yaml` run around execution at each level (`run`, `item`, `scenario`, and the experiment root): `pre:` steps before it, `post:` steps after it.

```bash
mas-lab benchmark run labs/lifecycle-control.lab/experiment.yaml --progress
```

For pipeline and figure workflows, see [Tutorial 3](../tutorials/03-experiments-and-analysis/README.md).

## Transport (protocol boundaries)

Listing `native` records A2A, MCP, and SLIM crossings as native
`transport.*` events (hooks on, internals off). Listing `otel` also emits
the observe-sdk names SCOPE already reads (`a2a.message.*`,
`slim.message.*`, `a2a.agent_card`, `mcp.tools.discovered`). Capture is
`native.transport`; projection and aliases are `otel.transport`. Neither
is a plugin. `mas-ctl chat agent.yaml --transport-observability a2a=off`
flips one protocol. See
[Transport observability](../references/transport-observability.md).

## Related

- [Event model](../references/event-model.md): the native announced stream
- [Transport observability](../references/transport-observability.md)
- [OpenTelemetry](../standards/opentelemetry.md)
- [ctl/tui.md](../ctl/tui.md): the same `--events*` flags
- [Web UI](../ui/index.md): browse run artifacts
- [glossary.md](../glossary.md): manifest terms
- [summarization.md](../manifests/summarization.md): summarizer and MCE judge models, and the summary system prompt in the log
- Example: [summarizer-override](https://github.com/ioc-project/mas-lab/tree/main/library-standard/examples/context/summarizer-override)
