<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- `config.yaml` takes inline `runtime:` (a RuntimeEngine `spec`) and `infra:` (infra rows) blocks, merged after the `runtime_refs` and `infra_refs` files and open to `--override workspace:runtime...` and `workspace:infra...`.
