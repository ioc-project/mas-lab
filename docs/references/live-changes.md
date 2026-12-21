<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Changing a live session

A session is a set of Mealy machines: the lifecycle (running, paused), the input queue, the history, the checkpoints, the
in-flight call, and the running spec. The spec you write is where an agent **starts**. After that, a plugin or an operator
changes the session through the control API (`ControlContract`), and nothing else. Reasoning effort, temperature, a
tool's `enabled` flag, a queue order and a pause are all the same kind of thing: a change to state that a machine protects.

This page is the one mechanism behind all of them.

## One vocabulary: the session-tree path

The vocabulary is the path the CLI `--set` overrides already use:

| Path | Names |
|---|---|
| `.agent.spec.models[main].temperature` | the `temperature` of the model row whose `id` is `main` |
| `.agent.spec.tools[*].enabled` | the `enabled` flag of any tool |
| `.session.queue` | the input queue |
| `.session.lifecycle` | running or paused |
| `.session.queue.input`, `.queue.steer`, `.queue.order` | the parts of the queue: append, steer the turn, reorder or cancel |
| `.session.history`, `.session.inflight`, `.session.checkpoints`, `.session.working_memory`, `.session.context` | the rest of the session |
| `.session.<x>.restore` | rewriting one of them from a checkpoint (`navigate`, `discard_last`) |
| `.state.usage` | a state map (see [State maps](state-maps.md)); writing one means publishing it |

`[*]` stands for any row. A pattern covers the paths below it: `.agent.spec.models[*].reasoning` covers `…reasoning.effort`.
The grammar, the parser and the schema check are the ones `mas-ctl` uses for `--set`; there is no second path language.

## Declaring: the plugin manifest

A plugin's library row says what it reads and writes, in that vocabulary:

```yaml
- type: design_pattern
  name: plan_then_act
  attributes:
    effects:
      reads:  [".agent.spec.models[*].temperature"]
      writes: [".agent.spec.models[*].reasoning.effort", ".session.queue"]
```

The manifest is read when the plugin is attached (`SessionManager.plugin_control`). A path that does not parse, or that
the Agent schema does not declare, refuses the plugin there. The handle the plugin gets (`ctx.handles.plugin_control(type, name)`)
can do only what it declared; a plugin that declared nothing can do nothing. The same data is what a later enforcer,
an audit or `mas-ctl validate` reads.

Declaring is optional. A plugin without `effects` still loads and runs as before; only what it changes in a live
session cannot be verified. `mas-ctl validate` of a library flags such a row (types that act on a session: governance,
context manager, assembler, memory, summarizer) with a warning, never an error. State maps use the same block:
`.state.<map>` under `writes` publishes the map, under `reads` it depends on it.

A handle has one scope: its `reads` and `writes`. There is no separate list of method names; what a control call may
be asked for is computed from the effects the call has (`EFFECTS`).

## Doing: one call, checked three ways

Every control call has an effect, listed in `EFFECTS` (`ctl/session/live_change.py`): `pause` writes `.session.lifecycle`,
`reorder_queue` writes `.session.queue`, `disable_tool` writes `.agent.spec.tools[*].enabled`. `_require` refuses a call
whose effect is outside what the caller declared, and traces the refusal.

A change to the spec is a list of `PATH=VALUE` assignments, applied by the code `--set` uses:

```python
control = ctx.handles.plugin_control("design_pattern", "plan_then_act")
control.set_spec_values(
    ctx.handles.session_id,
    changes={".agent.spec.models[main].reasoning.effort": "high"},
    reason="plan step",
)
```

The session then checks what the change **did**, not what the caller said. It compares the spec before and after:

1. every path that differs is inside the caller's `writes`;
2. every path that differs is read by some plugin (the engine's model settings, or a plugin's `effects.reads`),
   or the change would be silently ignored;
3. the result has no schema error and no model-catalog refusal that the spec did not already have.

## Atomic: one Mealy machine decides

`M_spec` (`runtime/session/spec_machine.py`) decides from the session state and the change:

| Verdict | When |
|---|---|
| `APPLY` | The session is live and the change is valid. |
| `BUSY` | The session is being checkpointed or is over. A snapshot never sees half a change. |
| `CONFLICT` | A guarded change was computed from a state that has since moved. Re-read and propose again. |
| `REJECT` | The three checks above found a problem. It never becomes a revision. |

All assignments of a call become one revision, or none does. The machine decides against the very spec the log then
appends to, so two writers never both pass. Nothing is locked. A snapshot restore returns the spec of that moment.

## Readers re-read when the hash moves

A plugin that depends on a path does not subscribe. Before using the value it compares the content hash of the spec-log
head with the one it last read, and resolves its settings again if it differs. The LLM engine does this on each model
call for every setting of a model row (temperature, sampling keys, output limits, `extra`, `reasoning.*`), so a call
sees the spec before a change or after it, never half of one. The engine resolves these itself from the spec; ctl
passes it nothing.

## Invariants

These are proved by `runtime/tests/test_live_change_invariants.py`:

- **Conformance.** For every control call, what changed in the session (measured) is inside what the call declares.
- **Refusal leaves no trace.** A caller that declared nothing is refused, and the session's state is unchanged.
- **Consistency.** After any sequence of live changes, refused ones included: the revisions form one chain, the log head is
  the hash of the current spec, the session runs that revision, the spec has no new schema error, the queue has no
  duplicate, and a snapshot restores the exact spec.
- **Declared writes are exercised.** A declaration no call ever makes is a finding: the walk must see each declared state
  change.
- **Measured resources.** Lifecycle, queue, history (checkpoint list), in-flight state, working memory, checkpoints and the
  spec.
- **A refused change never becomes a revision.**

The tests drive a real `SessionManager` and control API with a stand-in instance (no model call). The engine side, a
real `LiveLlmEngine` taking a spec change on its next call, is proved in `runtime/tests/test_running_spec_values.py`
with a scripted provider. No test calls a live provider.

## Making something changeable

1. The plugin that acts on it resolves it from the running spec when the hash moves.
2. Its library row lists the path under `effects.reads`.
3. A plugin that changes it lists the path under `effects.writes`.
4. A rule a schema cannot state goes in `mas/ctl/validate/model_settings.py`.
5. A new control call gets its line in `EFFECTS`; a test fails until it has one.

See [LLM reasoning](../manifests/llm-reasoning.md#changing-it-while-the-agent-runs) for an example.
