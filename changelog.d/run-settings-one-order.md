<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- One order for run settings: the command-line override (`MAS_LLM_*`, `CLICKHOUSE_*`, `NEO4J_*`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `MAS_SKILL_IMPL`) beats the spec value, and the spec beats the default. `MAS_LLM_VERIFY_SSL` off and `OPENAI_BASE_URL` keep their safety rules (verification can only be turned off by the override; the address only fills a spec that has none).
