<!--
  Copyright (c) 2026 PAIR Systems, Inc.
  SPDX-License-Identifier: Apache-2.0
-->
# GoodMem examples

Five small examples. In each one the agent says what it remembers and the Flavour says where (a GoodMem space).
They all compile without GoodMem (the memory is then a SQLite file), so you can read the result first with
`mas-ctl compile`.

Before a live run, install the package and set up a server, an embedder and an empty space, as in
[Set up a GoodMem to try it](../README.md#set-up-a-goodmem-to-try-it):

```bash
uv pip install -e contrib/library-memory-goodmem
```

Then, in each Flavour, replace `REPLACE-WITH-THE-SPACE-UUID` with the id of a space that has an embedder, and
`http://localhost:8080` with your service (`https://HOST` for HTTPS). Use an empty space of your own for each example.

Run the commands from this `examples/` directory.

| Example | Shows | Run |
| --- | --- | --- |
| [01-tools](01-tools) | The model decides when to search and store. | `mas-ctl chat 01-tools/agent.yaml --flavour 01-tools/flavour.yaml` |
| [02-context](02-context) | The best 3 matches for each turn are put in the prompt; the model has no memory tool. | `mas-ctl chat 02-context/agent.yaml --flavour 02-context/flavour.yaml` |
| [03-seeded](03-seeded) | Starting facts with keys; running it twice does not duplicate them. | `mas-ctl chat 03-seeded/agent.yaml -o 03-seeded/seed.yaml --flavour 03-seeded/flavour.yaml` |
| [04-two-memories](04-two-memories) | `facts` on GoodMem, `session_log` on the default SQLite file. | `mas-ctl chat 04-two-memories/agent.yaml --flavour 04-two-memories/flavour.yaml` |
| [05-shared-space](05-shared-space) | Two agents in one space, kept apart by agent name; `flavour-own-space.yaml` gives one agent its own space. | `mas-ctl chat 05-shared-space/mas.yaml --flavour 05-shared-space/flavour.yaml` |

To compare GoodMem with SQLite on the same questions, see the [lab](../labs/goodmem.lab).

These files are checked by the package tests (each Flavour row must be a valid GoodMem binding, each example must
compile). They have not been run against a live GoodMem service.
