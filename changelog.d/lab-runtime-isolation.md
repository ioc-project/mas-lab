<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- Job isolation (`thread` or `process`) is now the `isolation` field of the `RuntimeEngine` manifest (workspace `runtime_refs`); `benchmark run --isolation` only overrides it, and a lab without one runs in a thread as before.
