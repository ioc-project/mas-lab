<!--
  Copyright (c) 2026 PAIR Systems, Inc.
  SPDX-License-Identifier: Apache-2.0
-->
# goodmem.lab

Does a memory give the same answers on GoodMem as on SQLite, and does it matter whether the facts reach the model through
a tool or through the prompt? One agent, twelve facts about a trail runner, six questions, four scenarios:

| Scenario | Store | How the facts reach the model |
| --- | --- | --- |
| `sqlite-tools` | SQLite (the default) | the model calls `search_facts` |
| `goodmem-tools` | GoodMem | the model calls `search_facts` |
| `sqlite-context` | SQLite | the best 3 facts for the question are put in the prompt |
| `goodmem-context` | GoodMem | the same |

The agent is the same in all four. An overlay (`overlays/tools.yaml`, `overlays/context.yaml`) says how the memory is
used, and the Flavour (`flavours/goodmem.yaml`) says where it lives. The lab is self-contained: it does not use
`extensions.lab` or any other lab.

## Run

1. `uv pip install -e contrib/library-memory-goodmem`, then set up a server, an embedder and an empty space as in
   [Set up a GoodMem to try it](../../README.md#set-up-a-goodmem-to-try-it).
2. Set `url` and `space_id` in `flavours/goodmem.yaml`
   (`https://` for HTTPS). Seeds have keys, so a second run on the same space is a no-op; use a fresh space if you
   change the facts.
3. Use a tool-calling model. `experiment.yaml` asks for `gpt-4o` (`models.main`).

```bash
mas-lab benchmark run contrib/library-memory-goodmem/labs/goodmem.lab/experiment.yaml --dry-run   # plan only
mas-lab benchmark run contrib/library-memory-goodmem/labs/goodmem.lab/experiment.yaml --progress
```

## Read the result

`results/recall_runs.csv` has one row per run, `results/recall_summary.csv` one per scenario and question group
(`k1` one fact, `k2` two facts, `k0` none).

- `answer_correct`: the model's last answer holds every expected word. It compares the tools and the prompt paths.
- `searched`, `retrieved_ids`, `recall`: tool scenarios only. Which facts the search returned, and their share of the
  expected ones. A model may answer a `k1` question without searching; then `recall` is empty.
- A `k0` question (12 plus 30) needs no fact. A search on it counts against the memory's usefulness, not its correctness.

Twelve facts are too few to rank two stores. Read the lab as a check that the same agent gives the same answers on
both, and as a template: change the seed, the dataset and the questions for your own facts.

It has been dry-run (the plan is valid) and its parts are tested offline (Flavour binding, compile, scorer). It has not
been run against a live GoodMem service.
