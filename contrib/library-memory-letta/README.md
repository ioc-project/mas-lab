<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# library-memory-letta

[Letta](https://github.com/letta-ai/letta) core memory blocks as a MAS Lab memory backend. It lives outside the core:
nothing about Letta is in `library-standard`, the runtime or the root lock file. The guide for backend authors is
[Memory backends](../../docs/design/memory.md); the GoodMem package next to this one is the other worked example.

A block is one keyed item: its label is the key, its value the content. The blocks are Letta's own objects
(`Block`, `BasicBlockMemory`); this package is the `memory` contract on top of them.

## Use it

Letta pins `opentelemetry-sdk==1.30.0`, which cannot share an environment with `google-adk` (the skills library's
`all` extra). Install into a dedicated venv, from the repository root:

```bash
task install-lab LAB=labs/extensions.lab      # the lab venv, with this package in it
# or, in an environment of your own
uv pip install -e contrib/library-memory-letta
```

The agent says what it remembers, and does not name Letta:

```yaml
spec:
  memory:
    profile:
      context: {top_k: 50, section: Traveler profile}
```

The Flavour says where. The row names the plugin (`letta`, or its URN `mas.mem.letta`) or uses the `letta:core` address:

```yaml
spec:
  bind:
    memory:
      profile:
        plugin: letta
        recall: all          # every read returns every block; `search` (default) returns the blocks that contain the query
        blocks:
          - {label: persona, value: "I am a travel planner.", limit: 8000}
          - {label: human, value: "Alex likes museums.", limit: 8000}
```

A write sets the block named by `key` (and creates it when there is none). A value over the block's limit and a write
to a `read_only` block are refused with an error status.

## Example

`labs/extensions.lab` compares this memory, injected into the prompt, with vector retrieval on the trip-planner MAS
(`with-letta-memory`, `with-letta-factrecall`).

## Tests

```bash
uv pip install -e "contrib/library-memory-letta[dev]"
pytest contrib/library-memory-letta/tests
```

The tests run the memory conformance kit with stand-ins for Letta's two classes, so they need no `letta` install.
