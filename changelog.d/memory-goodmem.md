<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- GoodMem is a memory backend, in its own package `contrib/library-memory-goodmem`. Install it and bind a memory with a Flavour row `plugin: goodmem`, the service `url`, the `space_id` of an existing space and a `secret` for the API key (`ca_file` for a service with its own certificate). The package carries five examples and `goodmem.lab`, a self-contained lab that compares SQLite and GoodMem on one agent. Nothing in the core labs or libraries changes.
