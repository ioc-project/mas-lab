<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A layer's fatal failure (for example a cache miss that must not reach the model) now reaches the run result: `result.json` carries `failure_class` and the run is not retried, also when the failure came from a delegated agent (header `x-mas-turn-failure-class`).
