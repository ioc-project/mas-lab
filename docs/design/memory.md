<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Memory: one contract, any backend

Status: Implemented. This note records the design and the reasons for it. It is also the guide a new memory backend
author follows: [Write a memory backend](#write-a-memory-backend).

## The problem

An agent needs to remember facts between turns and sessions. Teams want to try different stores for the same agent: the
built-in SQLite file, a hosted memory service, a vector database. They want to compare them in a lab by
changing one line, and to run several at once (facts in one store, past conversations in another).

Before this design there was one path. A `memory-search` sample tool and the seed loader opened the built-in SQLite file
themselves, and the runtime held a list of backend names. The `spec.memory` block was accepted and never read.

## In short

```yaml
# The agent: what it remembers and how it uses each memory
spec:
  memory:
    facts:
      context: {top_k: 3}                                   # the best 3 matches go into the prompt, every turn
      tools: {search: recall_facts, store: remember_fact}   # and the model may search and write (names are yours)
    episodes:
      tools: {search: recall_episode}                       # model only: nothing is added to the prompt

# The Flavour: where each memory lives
spec:
  bind:
    memory:
      facts: acmes://memory.example.com/spaces/3f2a        # omit it: a SQLite file private to the agent
```

Compile checks the entries, writes where each memory lives into the compiled spec (`binding`) and, for a memory that
offers tools, adds the `memory` system plugin. Run `mas-ctl compile` to see it.

## Principles it follows

| Principle | What it means here |
| --- | --- |
| Orthogonal spec dimensions | *What* the agent remembers, *how* it is used and *where* it lives are three settings. Each can change alone, for example by an overlay. |
| Everything is a plugin behind a contract | A backend is a `memory` plugin. The kernel and the host code know the contract, never a backend. |
| Tiny runtime, no names in the core | Nothing names a backend. A library says which URL schemes are its own, the way protocol plugins do (`url_schemes` in `library.yaml`). |
| One way to do a thing | The address of a store is written in one place (`bind.memory`). Use of a memory is written in one place (its entry). No second spelling, no alias, no silent fallback. |
| The manifest lists what the model sees | A memory is visible to the model only through the tools its entry lists. It reaches the prompt only if its entry asks. |
| Secrets are references | A key is a `{secret: NAME}` reference in a `bind.memory` row, never a value and never part of a URL. A URL holding `user:password@` is refused. |
| Plugin isolation | A plugin reads only its own settings and the agent it serves. It imports no other plugin. The host code lives in `lib/memory`, shared, not in a plugin. |

## Three dimensions

| Dimension | Question | Where it is written | Default |
| --- | --- | --- | --- |
| What | Which memories does this agent have? | `spec.memory.<name>` | none |
| How used | Does the assembler read it? May the model read or write it? | `context`, `tools`, `lifetime` of the same entry | neither |
| Where | Which store, at which address, with which key? | Flavour `bind.memory.<name>` (or `bind.agents.<id>.memory.<name>`) | `sqlite:` |

A lab compares two stores with an overlay or a second Flavour that changes one `bind.memory` row. The agent spec is the
same in every arm.

### Why the address is not in the agent spec

The agent says *what* it remembers, not *where*: the same agent runs on SQLite in a tutorial and on a hosted service
in production. That is the line already drawn for models (`bind.llm`), tools (`bind.tools`) and agent links
(`bind.agent_comm`). The `sqlite:` default plays the part `local:` plays for communication: storage that needs nothing
set up.

### The address

A `bind.memory` entry is an address string, or a row with `url`, an optional `secret` and the backend's own fields:

```yaml
bind:
  memory:
    facts: sqlite:///data/{agent_id}-{name}.db         # {agent_id} and {name} are filled in
    notes:
      url: acme://memory.example.com/spaces/3f2a
      secret: {secret: acme-key}
      top_k: 8                                         # any other field is a backend parameter
  agents:
    triage:
      memory: {notes: acme://memory.example.com/spaces/triage}   # this agent only
```

The scheme (`sqlite`, `acme`, ...) picks the plugin. A scheme no installed plugin serves is an error at compile time, and it lists the schemes that are
served.

A row may name the plugin instead, by its name or its URN. The scheme then picks nothing: the plugin reads the address
itself, and a plugin that needs no address needs no `url`:

```yaml
bind:
  memory:
    facts:
      plugin: acme            # or the URN, mas.mem.acme; the same row as acme://memory.example.com/spaces/3f2a
      url: https://memory.example.com
      space: 3f2a
```

This is the way every other plugin is chosen (a name or a URN, with its parameters), so the address is only the
parameters. `acme://...` stays as the short form for a plugin that declares the scheme. A name that two installed
plugins answer to is an error that lists their URNs, and a name nobody answers to lists what is installed.

A server shared by several Flavours is named once as a `Memory` infra row and linked from `bind.memory`, as a `Sandbox`
row is:

```yaml
# infra/memory.yaml
apiVersion: infra/v1
kind: Memory
metadata: {name: team-memory}
spec:
  url: acme://memory.example.com/spaces/3f2a
  secret: {secret: acme-key}
```

```yaml
# Flavour
bind:
  memory:
    facts: {row: team-memory}
```

### Several memories at once

Each name is its own instance with its own binding. `facts` can be a hosted service while `episodes` is SQLite. Tools and prompt
sections carry the entry's name, so two memories never mix.

## Is memory a protocol? A stack?

Memory is a **capability** (the `memory` contract: read and write), not a protocol. A protocol is how two parties talk on
a wire. A remote store is reached over one (a hosted service over HTTP), but the memory is the contract on top.

The *address* of a store is a URL, as for protocols, and the same mechanism resolves it: the plugin declares
`url_schemes` and `connect_as: memory_store` in its `library.yaml` row. Memory is not stacked today. A `bind.memory`
row could later take `layers:` as an `agent_comm` row does (cache, identity, tracing) without changing a spec; the
`pre_memory_*` and `post_memory_*` hooks already see every operation.

## How a memory reaches the prompt and the model

- **Prompt (deterministic).** An entry with `context` registers a context source. The assembler hands context sources a
  `ContextRequest` whose `query` is the text of the user's turn. The source reads the memory with it and adds one
  section of the best `top_k` matches. The same turn gives the same section in every arm of a lab.
- **Tools (the model's choice).** An entry with `tools` makes compile add the `memory` system plugin to
  `spec.system_plugins`, the way `spec.skills` adds `activate_skill`. The plugin advertises one tool per operation
  (`search`, `store`, `forget`) under the name the entry gives, and routes the call to that memory. Each tool declares
  `semantics: {concept: memory, op: read|write|delete}`, so policies, traces and metrics treat every backend alike.
- A memory with neither is only a target for seeds.

Backends write none of this. They implement the contract; MAS Lab supplies the section, the tools and the checks.

### Instance lifetime

`lifetime` on the entry says how long an open store lives:

| Value | Behaviour | Use it for |
| --- | --- | --- |
| `session` (default) | One instance per memory, opened on first use, kept for the session, calls serialized by a lock per memory. Closed when the session ends (and, as a backstop, when the host is dropped). | SQLite, HTTP clients with a pool. |
| `call` | Opened and closed around each operation. Nothing stays open between calls. | A backend that cannot hold a connection, or a test that must not share state. |

A pool of instances was left out: one lock per memory is enough for a model that makes a call at a time, and a backend
that wants concurrency can pool inside its own client. A backend that raises is answered as `{"status": "error"}` to
the model, never as an exception through the turn.

## Seeds are not memories

`memory_seed` (and `--memory-seed`, and a dataset item's seeds) put starting facts into a memory so an experiment begins
from a known state. They are fixtures for a memory, the way tool fixtures are for a tool. They are written once, through
the contract, into the memory named by `into:` (the only memory, when there is one), before the first turn. A backend
never reads seeds and never knows a fact came from one. A seed with no memory to go into is an error that says so.

## What was decided, and what was left out

| Decision | Why | Left out |
| --- | --- | --- |
| Backend chosen by plugin name or URN, or by the URL scheme the plugin declares | A name is how every plugin is chosen; the scheme is the short form for one that declares it; nothing in the runtime lists backends; a new backend adds no core code | A `backend: <name>` field with names listed in the runtime |
| `bind.memory`, not a field of the spec | Same line as `bind.llm` / `bind.tools`; a lab swaps a store without touching an agent | An address in `spec.memory`; two ways to say it |
| `context` and `tools` are independent | The assembler's use is deterministic, the model's is a choice; a lab compares them | A single "inject" flag |
| One generic set of tools, names set by the entry | Every backend looks the same to the model and to traces; authors write no tool; two memories never collide | One tool class per backend; a fixed `memory-search` tool |
| The `memory` system plugin is implied by `spec.memory` | Same route as `activate_skill`: a semantic element of the spec triggers a plugin load, visibly, in the compiled spec | An implicit grant inside the runtime |
| `ContextRequest` for context sources | A source needs the turn's text to retrieve; one seam serves every source, and sources that ignore it keep working | A memory-specific hook in the assembler |
| A plugin may be several contracts | `SemanticMemoryPlugin` is a `memory` and a context-capable plugin at once; its row is registered under each type it fills | One class per contract |
| No silent fallback | An address nobody serves fails at compile with the served schemes listed; a bad entry fails at compile with the field named | Falling back to SQLite for an unknown backend |
| No `seed_in_context` switch | Seeds are fixtures; whether the prompt shows them is the entry's `context` | A flag on top of a flag |
| Store outside the checkpoint | A hosted store cannot be restored from a checkpoint; a file store already persists | Binding memories into checkpoints |

## Write a memory backend

A backend is one class and one `library.yaml` row. MAS Lab supplies the prompt section, the tools, the seeds, the
tracing, the lifetime and the isolation checks.

1. **Implement the contract.** Subclass `MemoryProviderPlugin`. Write `read_memory(memory_type, query)` and
   `write_memory(memory_type, payload)`. The query carries `search` and `limit`. Answer errors with
   `{"status": "error", "error": "..."}`. Optional: `delete_memory(memory_type, key)` (deletes one item by the key a search
   returned; answers `deleted: false` for a key that is not there; this is what the `forget` tool calls), `write_many(payloads)`
   for a faster seed load, `close()` to release a client.
2. **Build from the binding.** Write `from_binding(cls, binding)`. `binding` is a `MemoryBinding`: `name`, `agent_id`,
   `url`, `secret` (resolved by the host's secret store, never a literal) and `params` (the row's other fields). Parse
   the URL yourself; refuse what you do not understand.
3. **Declare it in `library.yaml`**, one row per contract the class fills (the registry holds one row per type):

   ```yaml
   - type: memory
     name: acme
     urn: mas.mem.acme
     module: library_memory_acme.plugin
     class: AcmeMemory
     attributes:
       url_schemes: {acme: http, acmes: https}
       connect_as: memory_store
   ```

4. **Keep the class declarations true.** `implements` lists every contract the class inherits. `USES` lists the APIs it
   asks of the host.
5. **Pass the kit.** `mas-ctl verify --plugin memory <name>` runs the memory kit, 33 invariants (ME-01 to ME-33). They ask
   that a write is found by a search, that a rewrite replaces and moves the version, that hostile queries are
   answered and a limit is honoured (and `has_more` says when it cut), that keys, metadata types and long contents are
   kept whole, that a retry adds nothing, that two plugins on one store lose nothing, that agents are isolated, that a
   delete removes exactly one item, can be repeated and is seen by every plugin on the store, that two agents on one store
   keep the same key apart, that a write is found after a crash, and that a store which is down is a failure and never an empty memory, with no part
   of its credential in what it raises or logs. Some invariants need a store you can break, a second plugin on the
   same store, or a plugin for another agent on it; a test in your package supplies them (`MemoryConformance.failing`,
   `.sibling` and `.other_agent`, see `library-standard/tests/test_memory_kit.py`). A search is judged by what it
   returns: a store that ranks by similarity answers every query with its nearest items, so "gone" means no returned
   item holds the content. Put a fake server in your tests; the kit must pass without a network.
6. **Document it** in the class docstring (it feeds the plugins reference): the URL form, the row's fields, what the
   service guarantees that the contract does not.

Where the code lives: first-party backends are `library-*` packages at the repository root. A vendor integration goes in
its own package under `contrib/` with its own owner and tests, depends only on the contract packages, and can later move to
its own repository: nothing about it changes, since the registry finds it by entry point.
