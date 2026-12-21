<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Local SCOPE / Neo4j for Tutorial 9

MAS-Lab Tutorial 9 (KG & SCOPE) serializes knowledge graphs in two ways:

| Store | How | This package |
| --- | --- | --- |
| `kg.jsonld` on disk | `normalize_events` / `normalize_otel` | always |
| Neo4j | `neo4j_push` + `infra/local-neo4j.yaml` | `[neo4j]` extra |

```bash
docker compose -f library-kg/docker/compose.yaml up -d
```

The compose file starts Neo4j 5 (Bolt on 7687, browser on 7474) with
authentication disabled; use it on a laptop only.

`bolt://localhost:7687` is the built-in default. For another server pass `--infra library-kg/infra/local-neo4j.yaml`
(edited), or declare a `neo4j` row in a `kind: Datastore` infra.

The SCOPE `norm.normalize()` path that Tutorial 9
uses for **OTel → KG** does not need this compose — it is an in-process Python
call (extra `[norm]`, installed from PyPI as `ioc-scope-norm`). Bring up the
full SCOPE stack (API, workers, UI) from the SCOPE repository when you want its
UI; it is not needed for the tutorial pipelines:

https://github.com/ioc-project/scope/blob/main/deploy/docker-compose/README.md

The ClickHouse instance SCOPE can ingest from belongs to `library-telemetry`
(`library-telemetry/docker/compose.yaml`).
