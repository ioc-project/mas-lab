<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- A run that ends with the runtime's `fatal` failure class (a governance plugin stopped it: a budget that blew up, a loop that never ends) is no longer retried, inside a run and in a later `mas-lab benchmark runs retry` round; a transient failure still is. `retry.params.retry_fatal: true` retries it anyway. A failed run records why: `failure_class` and, when the retrier stopped, `not_retried` in `result.json`, and a `failure_class` column in `results.csv`.
