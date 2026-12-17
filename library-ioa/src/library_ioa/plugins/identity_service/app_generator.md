<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# identity-service-app — make an agent an app of the AGNTCY Identity Service

| Field | Value |
|-------|--------|
| **ID** | `identity-service-app` |
| **Type** | `secret_generator` |
| **URN** | `mas.secret_generator.identity-service-app` |
| **Implementation** | `IdentityServiceAppGenerator` in `library_ioa.plugins.identity_service.app_generator` |
| **Parameters** | `org_key` (a `{secret: NAME}` reference, required), `prefix`, `python` |

The value it makes is the app's own API key. For each missing secret `mas-ctl` calls it once: it lists the apps of the
org, creates an A2A agent app named like the secret (without `prefix`) and returns the key the service gives back.

```yaml
# infra
identities:
  - {id: worker, scheme: agentbridge, params: {key: {per_agent_secret: app-key}}}
# config.yaml
secrets:
  generate: [{name: app-key, type: identity-service-app, params: {org_key: {secret: org-key}, prefix: app-key-}}]
```

The org key must be readable when the generator runs, so use it behind a `per_agent_secret` (made at bind, after the
store is installed), not as a plain `generate` entry. An app that exists while its secret does not is refused: the key
is shown once and is lost. The generator does not issue a badge.

## Compatibility

- **Origin:** the AGNTCY Identity Service (`github.com/agntcy/identity-service`), through its Python SDK
  `agntcy-identity-service-sdk`.
- **Pinned version:** not pinned. 0.0.9 was the one seen in a working install; the card does not claim a range.
- **Wrapped or reimplemented:** wrapped. Two SDK calls (`ListApps`, `CreateApp`) in a child process, because the SDK
  pins `mcp<2` and cannot be imported next to this library's MCP. No wire format is reimplemented.
- **Conformance run:** none exists that we know of. The tests run the contract kit (`secret_generator`) against a fake
  client; the SDK call sequence was exercised once against a real org with a throwaway agent (not repeatable offline).
- **Not verified:** that app creation is idempotent in the service, the badge flow (not done here), bulk creation.
