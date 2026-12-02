<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Snapshots vs checkpoints

This page explains how a run saves its state, restores it, and branches from it. Read it when you pause, fork, or resume a session.

## The problem

You want to rewind an agent run, try another path, or continue it in a new process. That needs a copy of the run state at one point in time.

- A *snapshot* is an in-memory copy of that state.
- A *checkpoint* is a snapshot written to disk, so it survives a process restart.

A *session* is one live run that you drive interactively. The *kernel* is the small core of the runtime that holds the agent state machine. See [Kernel primitives](kernel-primitives.md).

## Example: pause, save, resume

```bash
mas-ctl control persist --auto-stop      # write the checkpoint file
mas-ctl checkpoint fork ...              # prepare a copy to resume from
mas-ctl chat --load-checkpoint PATH      # continue in a new process
```

## Definitions

- A **snapshot** is an in-memory node. It holds kernel state, working memory, the spec revision, optional related-state fingerprints (the execute workspace), and optional named **state maps**. Taking one does not write to disk.
- A **checkpoint** is a snapshot written to disk. `persist(snapshot, store)` is the only bridge.

## State maps

The kernel owns typed maps for a session. A map is a dataclass whose fields are marked `state_field(...)`. Two owners, one mechanism:

- *Kernel maps* exist on every session (`accounting` counts admitted LLM and tool calls). A `permits` map also exists, but it has no state fields: one-shot identity-tool grants are process-local and never written to or read from a checkpoint.
- *Plugin maps* are declared by a plugin that extends `Stateful`. The name is `<agent id>/<plugin id>`. A second instance of the same Stateful governance plugin in an agent gets `<agent id>/<plugin id>/<n>` instead of raising an error; other owners pass `instance=`.

The checkpoint payload may include a `maps` object. Every declared map is written, also at its defaults. A map is encoded once per session snapshot (`registry.snapshot_and_digest()` gives the maps and the digest input from the same encoding). The snapshot **digest** covers only plugin maps that differ from their defaults and leaves out kernel maps, so a run that never filled a plugin map keeps the same snapshot id as before. Two snapshots with the same digest may still restore different kernel map values, so the digest does not prove equal restored state. A map or field that a payload does not name is left exactly as the owner has it: a checkpoint written before maps existed (no `maps`) loads and restores nothing, so what the loader built from the manifest (for example the system prompt) stays. Only what a session added travels (the driver keeps the `/steer` text in its own field; on load the system prompt is the manifest's, re-derived, followed by those additions).

Loading is checked, not trusted, and all or nothing. `registry.prepare_restore()` decodes every map against its declared annotations into temporaries (an `int | str` union tries its members in order; a nested dataclass is decoded with its own type hints). A wrong type or shape, an unknown tag, a number too large for a float, or a payload over the depth (32) or value (1,000,000) limit raises one error naming the map and the field, and nothing is applied. A field the runtime does not declare, at the top level or in a nested dataclass, is logged once per session and dropped. Applying then sets every map, and only after that runs every `after_restore`, so a hook sees all maps new. If anything fails, every map goes back to what it was. A map whose owner is not present yet is checked on arrival to be an object with string keys, kept aside with whether it was loaded or backtracked (and written again by the next checkpoint) until the owner declares it; it is then decoded and applied the same way.

The writer holds to the same limits: it refuses, naming the map, any value the reader's size or depth limit would refuse, so a checkpoint that was written can always be loaded. A map class must be a `@dataclass` with a default for every field; a class that is not, or a field without a default, is refused when the map is declared.

`SessionManager.restore_checkpoint` validates the maps first, then loads the kernel, then applies the maps. If applying fails after the kernel loaded, the error says the session is half restored and must be discarded.

The encoding is unambiguous: a bare JSON object is always a `dict` with string keys none of which starts with `$`; sets, frozensets, tuples, non-string-keyed dicts and non-finite floats are one-key tagged objects (`$set`, `$frozenset`, `$tuple`, `$pairs`, `$float`). Data can hold a key such as `$set`: it is written in the `$pairs` form. Decoding follows the declared type, so a payload cannot change the type of a field. Encoding twice gives the same bytes: a map holds no clock reading. A point in time is stored as an absolute `time.time()` float, which means the same after a load and after a rewind (there is no monotonic-clock field). Each collection is copied atomically while it is encoded, so a thread writing during a checkpoint cannot break the encoding, but a checkpoint taken during a turn may see one collection newer than another; checkpoints are taken between turns.

A plugin that is not the owner reads a map through `config.state.view(name)`. The view is read-only all the way down: dicts, lists, sets and nested dataclasses come back as read-only wrappers over the owner's objects, so a reader can neither write nor reach a writable value. Restore mutates the live object in place, including lists, so a reference the owner already holds stays valid.

Two instances of the same plugin class in one agent each need their own map name (`instance=` on `declare_into`); declaring a name another owner holds raises an error naming both. Declaring the same object twice is allowed. `merge` is checked against the field type when the map is declared: `union` needs a set, frozenset or dict, `max` an int or float (optionally `None`).

Handles (HTTP clients, sqlite connections, subprocesses, asyncio tasks) are not map fields. The owner re-creates them. A `:memory:` store can export its rows as data and rebuild the handle on load; a file database keeps its own file.

### Load and in-process backtrack

There are two ways back:

- **Load** (a new process, `fork`, `--load-checkpoint`): every declared field takes the checkpoint value. `merge: union` on a set adds the loaded value to whatever the host already has (a revocation is never undone by loading an older set); on a dict it keeps the host's other keys and takes the checkpoint value on a shared key. `merge: max` never lowers a number; NaN counts as the lowest.
- **In-process backtrack** (`/backtrack`, backtrack-on-error in a live session): a field declared `cumulative=True` is kept (real calls and real cost do not come back). Every other declared field is restored to the checkpoint value, like the kernel state.

A branch that should not count what an abandoned path spent resumes from a checkpoint in a new session.

### What a session keeps, and how each owner reaches the map

The rows below that hold a map were run through `instantiate_runtime`, a checkpoint, and `SessionManager.restore_checkpoint` into a new agent (`ctl/tests/test_state_wiring.py`). Permits and the identity guard keep no map (see Limits).

| Kept | Owner | How the session declares the map |
| --- | --- | --- |
| Admitted call counts | the kernel | every session |
| `/steer` text, text a user kept with `/skill`, the last user text, the turn index | the context assembler | `RuntimeInstance` |
| Identity revocations | the wallet (`Caller`) | the session binds its registry to the run's identity scope (`holders.bind_state`); a layer declares its wallet there when it is built, before or after |
| Which skills are activated, and their pinned bodies | the skill session state and the pinned-skills plugin | `RuntimeInstance` (the assembler's skill state, its plugin collection) |
| Tool state | a tool that extends `Stateful` | the manifest tool provider, named by the tool |
| Pending inbox envelopes | the activation host (`InboxState`) | the session declares the host into the agent's state registry; a restore neither duplicates nor loses a queued message |
| Anycast stickiness, channels the link moderates | a `local-group` link | the session hands its registry to the links of its agent (`StackAgentComm.declare_state`); a checkpoint restored before the chain opens waits for the link |
| `:memory:` semantic memory rows | `SemanticMemoryPlugin` | only when the plugin sits in the assembler's plugin collection (an embedding host); the agent manifest does not create one |
| Governance state (holds already asked, breakpoints already fired, recovery repeats), HITL operator turn | the plugin | the governance chain of the kernel config; the HITL responder given to the instance |

### Limits

- Permits are process-local. They are never written to or read from a checkpoint, so a forged `maps.permits` grants nothing, and an in-process backtrack leaves them as they are (a spent permit stays spent). A permit lapses `TTL_S` (300 s of wall clock) after the guard left it. The identity guard keeps no map: it allows a held call only when the intent carries `hitl_approved`, which the kernel sets after a human approval.
- A `:memory:` semantic store writes its document and chunk text (and embeddings) into the checkpoint. A store on a file keeps its own file and writes nothing.
- A group link saves the channels it moderates. A channel moderated by another agent is saved with that agent. Message headers that carry a credential (`Authorization`, `Proxy-Authorization`, `Cookie`, `Set-Cookie`, `X-Api-Key`, `Api-Key`, `X-Auth-Token`) are not written. The id counter is shared by the fabric: it never goes back (`cumulative`, `merge="max"`), so ids stay unique while other sessions keep using the fabric.
- Pending envelopes live on the activation host. A checkpoint restores each inbox once; a message received after the checkpoint stays on an in-process backtrack, a consumed one does not come back.
- `:memory:` semantic memory has a `stored` flag. A checkpoint taken before the plugin was used leaves the store as it was seeded instead of emptying it.
- A load does not give back what a checkpoint cannot hold: connections, running tasks, random generators, the `system_plugins` of `restore_checkpoint`.
- `spec.budget` ceilings count admitted calls on the `accounting` map, hits of the LLM response cache included, as `budget@v1` always did. A refused call answers the client with the old texts ("Budget exceeded: max LLM calls reached."). A TERMINATE carries a message to the client only when it is a budget ceiling refusal; any other plugin's reason stays in the governance event.
- Accounting counts each call id once. The `seen` set is pruned when a new user turn starts, never during one, so a batch of any size is counted once. It is realigned whenever the call-id allocator is rewound (a failed step, a load, `/reset`); counts themselves keep growing across a reset, as in v0.2.0.
- Calls of an agent loop use ids of 0 or below, so they never meet kernel ids. With `spec.budget`, a loop task counts as one tool call and is refused over `max_tool_calls`. In v0.2.0 the engine tracker did not see loop calls (with the `budget@v1` governance plugin they were already counted).
- `RuntimeInstance.from_parts` raises `ValueError` when `spec.budget` is set and the engine is not a live LLM engine (alone, wrapped or subclassed).

The `budget` plugin is the worked example: it holds no counts. It reads the kernel `accounting` map and TERMINATEs when a ceiling is reached. See [governance](../manifests/governance.md) (`budget`) and the plugin card next to `budget.py`.

## Save and resume

1. Pause the session.
2. Run `mas-ctl control persist`. Add `--auto-stop` to pause and persist in one step.
3. In another process, run `mas-ctl checkpoint fork`.
4. Run `mas-ctl chat --load-checkpoint`.

`mas-ctl control resume` only unpauses the live session. It does not load a checkpoint.

## The snapshot tree

Snapshots form a tree. Walking the tree moves a debug cursor. That does not change the live run. Promoting a branch replaces the live run. Discarding `session.branch()` restores the origin.

Restore also restores the spec revision current at that node. The same tools are enabled as when the node was taken.

## Related workspace state

File bytes are not part of kernel state. A `RelatedStatePlugin` (plugin type `related_state`) stores a fingerprint and a locator on the snapshot. `library-standard` ships two adapters:

- **git_worktree**: runs `commit-tree` onto `refs/mas-lab/...` with a private index. It does not move `HEAD` or the user index.
- **copy_dir**: copies a directory by content hash. Use it in tests and on hosts without git.

Restore replays those adapters. `SnapshotTree.from_events` rebuilds the tree identity from trace events. Bodies stay on the snapshot or the adapter.

## When snapshots are taken

- On an explicit `take_snapshot` or `branch`.
- At every governance decision at the egress (authorize) and ingress (validate) chokepoints, when governance is enabled for the run. *Governance* is the policy layer that approves or blocks tool calls.

## Why working memory is frozen

Governance snapshots run during a transition that still mutates the live object. So the kernel `QProduct` is copied into a frozen `CowKernel`. Working memory freezes in place.

The conversation archive is the same CoW grain: append-only `chunks{}` are
shared; each snapshot stores a **covering head** (id list + `archive_view_id`).
Live `/backtrack` retargets that pointer instead of restoring a second copy of
every message.

Disk `persist()` has two depths. **Shallow** (`portability: reference`) writes
the head and relies on `traces/archive/` (every chunk, not overflow-only).
**Deep** (`portability: self_contained`) hydrates payloads so the checkpoint
is portable without the archive. Archive disabled ⇒ deep only. See
[Deep vs shallow](../manifests/checkpoint.md#deep-vs-shallow) and
[Live backtrack](context-management.md#live-backtrack-copy-on-write-heads).

## See also

- [Kernel primitives](kernel-primitives.md)
- [Thin waist](thin-waist.md)
- [Tutorial 11: sessions and recovery](../tutorials/11-sessions-and-recovery/README.md)
- [Tutorial 13: control and debug](../tutorials/13-control-and-debug/README.md)