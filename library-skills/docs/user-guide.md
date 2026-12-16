<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# library-skills User Guide

`library-skills` implements the [Agent Skills specification](https://agentskills.io) for MAS Lab. Agents load specialised instructions on demand instead of carrying them all in the context window. This guide is for authors who write skills and attach them to agents.

Smallest example: list a skill in the agent manifest and chat.

```yaml
spec:
  skills:
    - answer-formatting      # ./skills/answer-formatting/SKILL.md
```

```bash
mas-ctl chat agent.yaml -q "What is the speed of light?"
```

## Progressive disclosure

| Tier | What the model sees | When | Token cost |
| ------ | --------------------- | ------ | ------------ |
| 1 — Catalog | Name + description of each skill | Session start (always) | ~50–100 per skill |
| 2 — Instructions | Full `SKILL.md` body | When model calls `activate_skill(name)` | <5000 (recommended) |
| 3 — Resources | Scripts, references, assets | When model calls `read_skill_file(skill, path)` | Varies |

The catalog holds each skill's name and when-to-use text from the frontmatter. The description tells the model when the skill applies and to call `activate_skill(name)`. The body says how to apply the skill and is not in the catalog. A description longer than 1024 characters is cut in the catalog with an ellipsis (the full text stays in the skill file).

## Step 1 — Write a SKILL.md

A skill is a directory containing a `SKILL.md` file:

```
skills/
└── answer-formatting/
    ├── SKILL.md            ← required
    ├── references/         ← optional: files loaded via read_skill_file
    └── scripts/            ← optional: scripts run via run_skill_script
```

The `SKILL.md` has YAML front matter and a Markdown body:

```markdown
---
name: answer-formatting
description: >
  Use when answering factual questions. Call `activate_skill("answer-formatting")`
  first and follow the loaded instructions; the catalog text is when-to-use
  only, not the layout.
tags: [formatting, qa]
---
# Answer Formatting

## Rules

1. Start with a **one-sentence summary**.
2. Follow with **2-3 bullet points** of supporting detail.
3. End with a confidence indicator: HIGH / MEDIUM / LOW.
```

Required front matter fields:

- `name`: must match the directory name (a mismatch logs a warning; the skill still loads).
- `description`: when to use the skill, plus a cue to call `activate_skill(name)` and follow the loaded body.

## Step 2 — Reference the skill in the agent manifest

```yaml
spec:
  skills:
    - answer-formatting      # relative to the manifest directory
```

The runtime searches for `SKILL.md` in:

1. `<manifest_dir>/answer-formatting/SKILL.md`
2. `<manifest_dir>/skills/answer-formatting/SKILL.md`
3. Walking up to the nearest `skills/` directory (library-level shared skills)

Every non-namespaced skill listed in `spec.skills` must resolve to an existing
`SKILL.md` through these search paths. A missing skill fails bootstrap with an
error naming the missing reference; it is never silently omitted from the
system prompt. A present file with invalid front matter is reported through the discovery parser's validation warnings.

## Step 3 — Skill tools (implicit, or explicit in the manifest)

The model sees nothing from the skills system by default.

Listing at least one skill adds `activate_skill`, `list_skill_files` and `read_skill_file` as system tools, enables the LLM tool loop so the tools are advertised, and injects the catalog (name + frontmatter description) into the system prompt.

```yaml
spec:
  skills:
    - answer-formatting
```

If a listed skill has a `scripts/` directory with at least one file,
`run_skill_script` is added the same way.

To declare the same tools explicitly:

```yaml
spec:
  system_plugins:
    - activate_skill
    - run_skill_script   # even if no skill ships scripts yet
```

The older explicit form, a YAML ref (`skills:tools/skill-access.tool.yaml`), still works. You can also use the overlay:

```bash
mas-ctl chat agent.yaml \
  -o skills:overlays/skills.yaml \
  -q "What is the speed of light?"
```

## What the model receives

**Session start (tier 1):**

```
## Available Skills

Listed skills show name and when-to-use from each skill's frontmatter.
Full instructions load via `activate_skill(name)`.

- **answer-formatting**: Use when answering factual questions. Call
  `activate_skill("answer-formatting")` first and follow the loaded
  instructions; the catalog text is when-to-use only, not the layout.
```

**After calling `activate_skill("answer-formatting")` (tier 2):**

```xml
<skill_content name="answer-formatting">
# Answer Formatting

## Rules
...

<skill_resources>
  <file>references/examples.md</file>
</skill_resources>

</skill_content>
```

## Available tools

### `activate_skill(name)`

Loads the full `SKILL.md` body. Returns the Markdown body (front matter stripped) wrapped in `<skill_content>` tags, plus a listing of bundled resource files.

```json
{"name": "answer-formatting"}
→ {"content": "<skill_content name=\"answer-formatting\">...", "skill": "..."}
```

The `unload` parameter is off by default, is not advertised and is not part of the Agent Skills spec. Opt in on the skill engine:

```yaml
spec:
  context_sources:
    - native:
        allow_unload: true
```

When enabled, the same tool also accepts `unload=true` to unpin a loaded
skill. The catalog listing stays; prior tool results in the transcript are
not rewritten.

```json
{"name": "answer-formatting", "unload": true}
→ {"notice": "Skill 'answer-formatting' is no longer in force. ...", "deactivated": true}
```

### `list_skill_files(skill)`

List all files in a skill's directory (except `SKILL.md` itself).

```json
{"skill": "answer-formatting"}
→ {"skill": "answer-formatting", "files": ["references/examples.md"]}
```

### `read_skill_file(skill, path)`

Reads one file from the skill's directory. The path is relative to that directory; paths that escape it are rejected.

```json
{"skill": "answer-formatting", "path": "references/examples.md"}
→ {"content": "# Examples\n...", "skill": "...", "path": "..."}
```

## Restricting tools with `allowed-tools`

A skill may list tools in its front matter (`allowed-tools: python bash`, tool names separated by spaces). The Agent Skills spec calls the field experimental and defines it as a list of tools that are "pre-approved to run": a permission grant, not a restriction. MAS Lab has two modes:

- **Permissive (the default).** The list is stored and returned with the skill, and nothing else happens: it is informational and no tool call is refused because of it.
- **Hardened.** The `gov_skill_allowed_tools` governance plugin (`skill_allowed_tools` is a shortcut) enforces the list as a restriction while the skill is active. This is stricter than the spec, which only pre-approves. The `with-hardened` Control of library-standard lists it as an optional row (`optional: true`, by id only), so `--flavour prod-hardened` enables it when library-skills is installed and skips it with no error and no notice when it is not; the enforcement is on there and nowhere else. See [Hardening for production](../../docs/references/hardening.md#the-levers).

To turn it on without the Flavour, name the plugin in `spec.governance`:

```yaml
spec:
  governance:
    - gov_skill_allowed_tools            # on
    # - gov_skill_allowed_tools: {enabled: false}   # named but switched off
```

The rule, checked before every tool call at the kernel's egress chokepoint (so it holds for local, MCP, delegation and engine tools alike):

- While at least one active skill has a non-empty `allowed-tools`, the model may call only the tools in the union of those lists, plus the skill tools (`activate_skill`, `list_skill_files`, `read_skill_file`, `run_skill_script`). Entries are tool names, matched exactly.
- A skill with no list restricts nothing and adds nothing. With no active skill that has a list, every call passes.
- A skill is active from its activation until it is unloaded (`activate_skill(name, unload=true)`, see `allow_unload`); a checkpoint restore keeps it. Unloading lifts that skill's part of the restriction at once. A skill the model never unloads restricts the whole session, and `auto_load: true` activates every listed skill at the start.
- A refused call comes back to the model as a tool error that names the skill and its allowed tools, never the call's arguments. The call does not run.
- Calls the model emits in the same step as `activate_skill` are judged before the skill is active.

A governance chain replaces the default egress policy (`hitl_on_tool` and the destructive profiles), as for any governance plugin: put it next to `gov_no_undeclared_tool` or the plugins you already use.

## Shell tool (optional — trusted environments only)

`run_skill_script` executes scripts from a skill's `scripts/` directory.
It is added implicitly when a listed skill already has a `scripts/` file.
To opt in without shipping scripts, declare the system tool (or set
`auto_inject` on the skill engine). A skill that only uses one-off commands
(see below) has no `scripts/` file, so it needs this opt-in:

```yaml
spec:
  system_plugins:
    - run_skill_script
```

Or use the shell overlay:

```bash
mas-ctl chat agent.yaml \
  -o skills:overlays/skills-shell.yaml \
  -q "Analyse this data"
```

Warning: enable this only in trusted environments where skill scripts have been reviewed. The subprocess runs with the agent process's operating-system permissions.

### One-off commands

A `SKILL.md` can tell the agent to run a published package directly, with no
`scripts/` file ([Agent Skills: one-off commands](https://agentskills.io/skill-creation/using-scripts#one-off-commands)).
The agent passes the command as an argv list in `command`, instead of `script`:

```json
{"skill": "my-skill", "command": ["uvx", "ruff@0.8.0", "check", "."]}
```

- Allowed launchers: `uvx`, `npx`, `bunx`, `pipx run`, `deno run`, `go run`. Anything else is rejected.
- Native skill backend only. The command runs from the session state directory (the skill folder is in `MAS_SKILL_DIR`), in the same sandbox as scripts (filtered env, resource limits, 120 s cap). What a script or command prints is returned as it is: do not print `MAS_SKILL_DIR` in a script, the model would see the host path.
- A file of the skill is named by its path in `<skill_resources>`: an argument that is exactly such a path (`references/rules.md`, `scripts/check.py`) is replaced by the file's real path before the command runs. The model never sees the host path. Any other argument is passed as written, and the launcher (first item) is never replaced.
- Pin versions (`ruff@0.8.0`) and state prerequisites (`Requires uv`) in `SKILL.md`. The launcher must be on the agent's `PATH`.

To grant it to every skill-declaring agent in a deployment without hand-listing
the tool ref on each one, opt in per-deployment instead:

```yaml
spec:
  context_sources:
    - native:
        auto_inject: true
```

## Overlays reference

| Overlay | What it adds |
| --------- | ------------- |
| `skills:overlays/skills.yaml` | Explicit `activate_skill` (same tools are implicit if `spec.skills` is listed) |
| `skills:overlays/skills-shell.yaml` | Explicit `activate_skill` + `run_skill_script` |

## Quickstart example

`examples/quickstart/` is a runnable example that shows the before and after effect of adding a skill overlay.
