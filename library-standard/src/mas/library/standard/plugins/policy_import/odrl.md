<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# odrl — a policy document as a veto table

| Field | Value |
|-------|--------|
| **ID** | `odrl` |
| **Type** | `policy_importer` |
| **URN** | `mas.policy_importer.odrl` |
| **Implementation** | `OdrlImporter` in `mas.library.standard.plugins.policy_import.odrl` |
| **Parameters** | none |

Reads a policy written as a subset of ODRL (permission, prohibition, duty, constraint; JSON-LD or YAML) and writes one `machine/v1` table that vetoes `dp_scheduler.call`. A tool the policy names is closed: a call is allowed only when a permission says so, a prohibition always wins, a duty of `obtainConsent` waits for a human's yes for that very call (from the role the duty names, when it names one), a constraint may read a declared counter such as the total refunded so far, and anything else is refused. What is read, what is refused by name and the limits: [Policy and workflow import](../../../../../../../docs/references/policy-import.md).
