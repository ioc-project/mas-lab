<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# `mas-ctl compile`

`mas-ctl compile` applies a manifest and its overlays, then writes the resolved spec. Use it to see what `chat` or `run-mas` will load. Part of [References → CLI](../references/index.md#cli). Topic index: [command line](index.md).

Terms: a *manifest* is a YAML file that declares an agent or a MAS. An *overlay* is a small YAML file merged on top of a manifest. `--control` attaches a Control; observability and governance stay on the Control and are not copied onto the compiled spec. Passing a Control with `-o` is deprecated. See the [glossary](../glossary.md) and the [overlay manifest](../manifests/overlay.md).

## The three commands most people run

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml                       # prints the resolved Agent YAML on stdout
mas-ctl compile agent.yaml -o overlays/tools.yaml -O compiled-agent.yaml   # writes it to a file
mas-ctl compile mas.yaml -o overlays/linear.yaml -O ./compiled/            # writes mas.yaml plus agents/ to a folder
```

## Other manifest kinds

`compile` also accepts any document with a registered schema: infrastructure leaves (`InfraMiddleware`, `LLMProxy`, `ToolServerRegistry`, `Application`, `RuntimeEngine`), tools, libraries, datasets, deployments, experiments, and pipelines. The override prefix is that file's kind (`agent:`, `infra:`, `flavour:`, `library:`, `config:`, …). For documents without a declared kind, select the schema with `--kind` (for example `config`).

```bash
mas-ctl compile infra/llm-cache.yaml \
  --override 'infra:spec.params.allow_write=true' \
  --override 'infra:spec.params.raise_on_miss=false'
mas-ctl compile config.yaml --kind config \
  --override 'config:defaults.model="my-model"'
```

The result is a single document, printed or written with `-O`. The original file is unchanged. Non-Agent/MAS documents receive no runtime defaults or reference expansion. File overlays on those targets are rejected; use ordered `--override` assignments. Omitted fields the schema documents may be created. Values and the result are checked against the selected schema. `$op` is only available for existing supported spec overlay targets.

## What "resolved" means

The resolved spec is the Agent or MAS document in memory before bootstrap wiring. Agent overlays are merged and omitted runtime defaults are filled. `--control` and Flavour `spec.control` attach Control documents; observability and governance stay on the Control and are not copied onto the agent. Overlay patches that set those keys target `kind: Control`. Event plugins stay off the compiled spec. Bootstrap wiring then adds delegation tools, injects skills, and expands tool refs to files.

`compile` applies `target.kind: Agent` overlays onto each nested agent file.

`compose` and `run-mas` behave differently. They merge MAS overlays onto the MAS document (workflow, agency `$op`, models). They merge per-agent overlay patches onto the referenced Agent YAML when that file loads. Form A rows stay `{id, ref}`.

`mas-ctl compose` emits the effective bind and the placement plan. Use `compile` to inspect or snapshot YAML. Use `compose` to inspect runtime bind and placement.

## Task guide

### Print the resolved Agent

```bash
mas-ctl compile docs/tutorials/01-building-an-agent/agent.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/tools.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/skills.yaml \
  -o docs/tutorials/01-building-an-agent/overlays/memory.yaml
```

Repeat `-o` to stack overlays. Later overlays win.

### Save one agent to a file

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml -O compiled-agent.yaml
```

### Save a MAS as a folder

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml -O ./compiled/
```

The folder holds `mas.yaml` and an `agents/` directory with rewritten refs.

### Save a MAS as one file

```bash
mas-ctl compile mas.yaml -o overlays/linear.yaml --layout bundle -O team.yaml
```

Agents are inlined under `spec.agency.agents`.

### Patch one field without an overlay file

```bash
mas-ctl compile agent.yaml --override '.agent.spec.context.role="reviewer"'
```

Use `.agent` for a standalone Agent. Use `.mas` for a MAS, and `.mas.agent[id]` for one nested agent. See [Agents in a MAS](overrides.md#agents-in-a-mas).

### Cap tokens on every model entry

```bash
mas-ctl compile agent.yaml --override '.agent.spec.models[*].max_tokens=4096'
```

### See only the overlay merge

```bash
mas-ctl compile agent.yaml -o overlays/tools.yaml --no-defaults
```

Explicit values are never overwritten, with or without defaults.

## Output layouts

`--output` / `-O` is a folder for a MAS tree. It is a file for a single agent and for `--layout bundle`. Omit it to print a bundle document on stdout.

| Layout | Agent | MAS | Use it to |
| --- | --- | --- | --- |
| `auto` (default) | File or stdout | A directory gives a tree. A `.yaml` path gives a bundle. | Cover the usual cases. |
| `tree` | `agent.yaml` in a folder | `mas.yaml` plus the original `agents/…` paths | Diff, re-validate, or re-run with the same file layout. |
| `bundle` | One Agent YAML | One MAS YAML with inlined Agent documents | Snapshot or review what the runtime saw. |

A bundle is valid input. `agency.agents` accepts either `{id, ref}` or a full `kind: Agent` document. A folder is better for editing. It also suits `mas-ctl validate` and `run-mas`, which expect separate agent files.

Relative tool and skill refs are not rewritten. Library scheme refs such as `samples:tools/…` stay portable. A ref such as `../../tools/foo.tool.yaml` still resolves from the original agent directory, not from the compiled tree.

## Defaults that compile fills

Omitted plugin slots are filled from the same accessors the runtime uses (`defaults.yaml`).

The model is not baked in. An omitted Agent or MAS model compiles to `any`. At run time the model follows the [MAS model resolution](../manifests/mas.md#modelentry) chain (CLI, Agent, MAS, experiment, infra `models.defaults.llm`, workspace `config.yaml`). The package `defaults.yaml` model is not used.

- `spec.design_pattern`: package default `react`. The string `design_pattern: cot` equals `{type: cot}`. Compile fills `params.max_cot_pass: 1` and `parallel: true`. It omits `max_steps` unless the agent or an overlay sets it.
- `spec.models[0]`: `model: any` when omitted. At run time it inherits from the MAS, experiment, infra, then local `config.yaml`. A row that names a model also gets `context_window`, `max_tokens`, `temperature` (`0.7` unless the catalog says otherwise) and `on_truncation`.
- A MAS gets no defaults of its own: its `spec.models` stays as written (omitted means `any`). Each agent gets the defaults above. A compiled agent file does not carry `spec.agency`, which a run copies from the MAS, so the written tree validates.
- A limit that is unset is omitted (`max_steps`, `max_spawns`, a timeout): nothing in a compiled file hides a limit. See [limits](../references/hardening.md#limits-none-by-default-set-in-the-posture).
- `spec.context_manager`: `summarising`, `keep_turns` 10, `hysteresis_ratio` 0.1, `summarizer: llm`, safety margin 0.1.
- `spec.assembler`: package default `assembler`. Compile fills `emit_segments: true` and `always_reassemble: false`.

The runtime resolves automatic context windows after infra model mappings. Compile does not freeze an unknown or remappable model to a generic window. Unknown models use the 128,000-token fallback and log a warning. See [Context Management](../references/context-management.md).

## Options

| Flag | Default | Description |
| --- | --- | --- |
| `-o` / `--overlay` | none | Overlay YAML. Repeatable. Later wins. |
| `--control REF[@SELECTOR]` | none | Attach a `kind: Control` file (repeatable). Observability and governance stay on the Control; compile does not copy them onto the agent. |
| `--flavour NAME\|PATH` | omitted (`local`) | Flavour whose `spec.control` attaches Controls the way `chat` does. Compile does not copy those lists onto the agent. |
| `--override PATH=VALUE` | none | Schema-backed session-tree override. Repeatable. Applies after overlays. |
| `--kind SCHEMA` | none | Registered schema for a document without a declared kind. |
| `-O` / `--output` | stdout | Directory or YAML file to write. |
| `--layout auto\|tree\|bundle` | `auto` | Output shape. See the layout table. |
| `--no-defaults` | off | Skip filling runtime defaults. |
| `--no-validate` | off | Skip schema validation. |
| `--no-header` | off | Omit the generated-by comment. |

Flavour and infra file overlays are skipped when compiling Agent/MAS specs. You cannot apply a MAS overlay to an Agent manifest. Other kinds take `--override` with that kind as the prefix (or `--kind` when the file has no `kind:`).

For target names, patch schemas, selectors, wildcards, precedence, and compatibility rules, see the [override reference](overrides.md) and the [overlay manifest reference](../manifests/overlay.md).

## See also

- [Tutorial 1](../tutorials/01-building-an-agent/README.md): overlay stack
- [Tutorial 2](../tutorials/02-creating-a-mas/README.md): MAS topology overlays
- [`mas-ctl compose`](mas-ctl.md#other-commands): effective bind and placement
- [summarization.md](../manifests/summarization.md): compiled `summary_threshold`, summarizer model, and `params.instructions`
- Example: [summarizer-override](https://github.com/ioc-project/mas-lab/tree/main/library-standard/examples/context/summarizer-override)
