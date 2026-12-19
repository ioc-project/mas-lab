<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# bpmn — a workflow document as a table

| Field | Value |
|-------|--------|
| **ID** | `bpmn` |
| **Type** | `policy_importer` |
| **URN** | `mas.policy_importer.bpmn` |
| **Implementation** | `BpmnImporter` in `mas.library.standard.plugins.policy_import.bpmn` |
| **Parameters** | none |

Reads a workflow written with BPMN's element names (sequence flow, exclusive gateway, service task, user task, start and end events; as YAML, JSON or BPMN 2.0 XML read without expanding any entity) and writes one `machine/v1` table that vetoes `dp_scheduler.call` and follows `dp_scheduler.result`: a tool of the process is allowed only at a step that expects it, a user task on the way waits for a human's yes for that call (from its role), a gateway's flows are tried in order with a `default`, a `case` argument keeps one position for each case, and the process moves on when the call's result is ok. What is read, what is refused by name and the limits: [Policy and workflow import](../../../../../../../docs/references/policy-import.md).
