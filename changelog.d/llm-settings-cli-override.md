<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- `MAS_LLM_*` and the related run keys are read once by the command line into the job's settings, with the same order as before (the spec still wins for the cache path and flags, streaming, the scheduler state path, TLS and the skill implementation); the stable form of each is in the spec, `eval_mce` takes `offline: true`, and a lab worker carries the bound LLM-cache default path.
