<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# identity-service-badge — issue an Identity Service badge for an exposed agent

| Field | Value |
|-------|--------|
| **ID** | `identity-service-badge` |
| **Type** | `lifecycle_hook` |
| **URN** | `mas.lifecycle_hook.identity-service-badge` |
| **Implementation** | `IdentityServiceBadgeHook` in `library_ioa.plugins.identity_service.badge` |
| **Events** | `agent.opened` |
| **Parameters** | `prefix`, `python` |

On `agent.opened` it issues a badge for the agent's card. The card holds the agent's did. The hook makes no app and
keeps no secret: the app and its API key come from the `identity-service-app` generator, and the key is the secret named
`prefix` plus the agent id. The hook reveals that key, serves the card on a loopback port while the SDK call runs, and
fails (so `on_error: fail` can stop the start) if the key is missing or the call fails. The error names the error type
only, never the SDK's text.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: badges}
spec:
  hooks:
    - id: badge
      plugin: identity-service-badge
      events: [agent.opened]
      on_error: fail
      params: {prefix: app-key-, python: /path/to/sdk-env/bin/python}
```

## Compatibility

- **Origin:** the AGNTCY Identity Service (`github.com/agntcy/identity-service`), through its Python SDK
  `agntcy-identity-service-sdk`.
- **Pinned version:** not pinned. 0.0.9 was the one seen in a working install; the card does not claim a range.
- **Wrapped or reimplemented:** wrapped. One SDK call (`IdentityServiceSdk(api_key=...).issue_badge(card_url)`) in a
  child process, because the SDK pins `mcp<2` and cannot be imported next to this library's MCP. No wire format is
  reimplemented.
- **Conformance run:** none exists that we know of. The tests run the lifecycle hook kit against a fake client.
- **Not verified:** a badge against a real org with this hook; that the service accepts a card named like the app when
  the exposure's own card has another name.
