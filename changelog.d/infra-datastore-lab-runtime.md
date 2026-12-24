<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- The infra model has a new kind `Datastore` (`spec.stores`: `neo4j`, `clickhouse`, `otel` or any name; passwords are SecretRefs), so store connections live in the spec; CLI flags only override.
