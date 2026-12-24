<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A job's run settings (the `MAS_LLM_*` keys, the model, the skill and judge switches) travel in the job spec and are read per job (`mas.runtime.settings`), never from the process environment below the command line. Two campaigns with different models share one controller daemon; `benchmark run --isolation thread|process` picks a thread (default) or a child process per job, and a job with its own working directory runs in a process. The `hostenv` overlay is removed.
