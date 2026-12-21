<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A service's plain `env:` values now belong to one job: two benchmarks in one process may give the same variable different values, and a service of one job never sees another job's (the shared registry and its conflict error are gone; a `{secret: NAME}` still reaches only its own child).
