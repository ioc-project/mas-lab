<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- The Letta core memory moved from `labs/extensions.lab` to its own package, `contrib/library-memory-letta`, with its conformance-kit test. `extensions.lab` still runs its Letta scenarios; `task install-lab LAB=labs/extensions.lab` installs the package into the lab venv.
