<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- Agent memory is selected through the plugin registry, not a list of names in the runtime. `spec.memory` is a map of named memories, each with `context` (matches go into the prompt every turn), `tools` (the model may search and write, under names you choose) and `lifetime`; the Flavour's `bind.memory.<name>` says where each lives by address (`sqlite:///path`, the scheme a memory plugin declares in `url_schemes`, or `{row: NAME}` naming a shared `Memory` infra row); `memory_seed` fills a memory before the first turn through the same contract (`into:` names it). The `memory-search` sample tool, `memory: semantic`, `memory.types`, `seed_in_context` and the `--memory ID` backend id are removed: see [Memory](docs/design/memory.md), which is also the guide for writing a backend. Context sources now receive a `ContextRequest` carrying the turn's text.
