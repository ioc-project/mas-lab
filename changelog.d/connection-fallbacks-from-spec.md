<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- ClickHouse, Neo4j and OTLP endpoint fallbacks now also come from the bound `Datastore` row (then the user connections file); `CLICKHOUSE_*`, `NEO4J_*` and `OTEL_EXPORTER_OTLP_ENDPOINT` still work as the last fallback (the command line reads them once), and a step parameter or CLI flag still overrides.
