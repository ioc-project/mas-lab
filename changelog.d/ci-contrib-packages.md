<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- CI tests the `contrib/` packages. A change under `contrib/library-memory-goodmem/` or `contrib/library-memory-letta/` runs that package's lint, tests and the 90% changed-line coverage gate, like a core library; before, nothing ran them.
