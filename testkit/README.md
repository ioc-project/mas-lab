<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-testkit

Test support for MAS Lab, kept out of every runtime and library package. A development dependency only: no package
under `runtime/`, `ctl/`, `library-*` or `lab/` imports it or depends on it (`tests/test_testkit_isolation.py` enforces
this).

| Package | What it holds |
| --- | --- |
| `mas.testkit.contracts` | Conformance checks and invariants for a contract (identity schemes, design patterns, layers, agent_comm links). `mas-ctl verify --plugin NAME` runs every contract a registered plugin implements (`--kind`, `--only` narrow it) and `mas-ctl verify --plugin KIND TARGET` the checks of a design pattern, system plugin, receive API, governance plugin, context manager or call layer, registered or third-party; `mas-ctl verify SPEC` says what a spec is guaranteed from their certificates. Third parties install the distribution to certify their own implementations. |
| `mas.testkit.contracts.kernel_limits` | The kernel's own production limits (tool timeouts, `traces.max_bytes`, the `sys_stats` record), checked against the kernel in the process with no plugin to certify; its tests replace each enforcement with one that does not enforce. |
| `mas.testkit.mocks` | Mock implementations the checks and the tests run against (`MockScripted`, `MockSignedBadge`, `MockPresentationExchange`, `MockChannel`, `MockLower`, `MockLink`). Its `library.yaml` registers the `signed_badge` mock scheme the identity tutorial names. |
| `mas.testkit.ctl` | Helpers for tests and tutorial checks that drive `mas-ctl`. |
| `mas.testkit.hostenv` | The pytest plugin that gives each test the host environment and the in-memory test secrets; registered as a `pytest11` entry point, so pytest loads it once the distribution is installed. |

One distribution, not two: the contract checks build on the mocks (a request builder, a secret store, a canary), so a
second distribution would only add a dependency edge between two things that always ship together, and there is a
single reason to install either (to test against MAS Lab contracts).
