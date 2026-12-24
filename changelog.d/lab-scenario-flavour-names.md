<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A scenario's `flavour:` in a lab experiment now takes a path ending in `.yaml` (relative to the experiment file), a name from the experiment's `flavours/` folder, or a bundled flavour. A flavour that matches none of them stops the run with a clear error; before, the scenario silently ran on the default flavour.
