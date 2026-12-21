<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Local OTel collector and ClickHouse

```bash
docker compose -f library-telemetry/docker/compose.yaml up -d
```

Point the lab at them with `--infra infra/local-otel.yaml` and `--infra infra/local-clickhouse.yaml`, or declare the
`otel` and `clickhouse` rows of a `kind: Datastore` infra once (see `docs/manifests/infra.md`, Datastores).

Images: `otel/opentelemetry-collector-contrib` and `clickhouse/clickhouse-server`.
The collector config is `otel-collector.yaml` in this directory (OTLP HTTP `:4318`
plus ClickHouse `otel_traces`). Used from [Tutorial 8 — Telemetry](../../docs/tutorials/08-telemetry/README.md).
