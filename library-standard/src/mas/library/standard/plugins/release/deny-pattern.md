<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# deny-pattern — refuse what leaves when it matches

| Field | Value |
|-------|--------|
| **ID** | `deny-pattern` |
| **Type** | `release_policy` |
| **URN** | `mas.release_policy.deny_pattern` |
| **Implementation** | `DenyPattern` in `mas.library.standard.plugins.release.deny_pattern` |
| **Parameters** | `deny`: regular expressions; `ignore_case`. Who may receive a match is the `authorize` policy of the `release` layer |

A match is denied with the code `matched`. The text, the pattern and the recipient never appear in the decision. See
[Release](../../../../../../../docs/references/release.md).
