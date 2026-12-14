<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# gov_egress_allowlist — GovernancePlugin

| Field | Value |
|-------|--------|
| **ID** | `gov_egress_allowlist@v1` |
| **Alias** | `gov_egress_allowlist`, `egress_allowlist` |
| **Kind** | governance |
| **URN** | `mas.gov.egress_allowlist` |
| **Implementation** | `EgressAllowlistPlugin` in `mas.library.standard.plugins.governance.egress_allowlist` |
| **Manifest keys** | `spec.governance` (a Control) |

BLOCKs a `TOOL_CALL` whose arguments carry an `http(s)` or `ws(s)` url to a host that is not on
`allowed_hosts`. A tool call to a listed host, and every other call, is allowed. Declare it in a Control; it has
no effect when it is not declared, and it refuses to start without a non-empty `allowed_hosts`.

```yaml
apiVersion: control/v1
kind: Control
metadata: {name: production-egress}
spec:
  governance:
    - gov_egress_allowlist:
        allowed_hosts: [api.example.com, "*.internal.example.com"]
```

| Attribute | Meaning |
|-----------|---------|
| `allowed_hosts` | Required. Host names or `*.suffix`, compared on the whole host. A bare `*`, a port, a path or an empty list is refused at start. |

What it judges: strings that parse as an `http(s)` or `ws(s)` url, or as a `//host/path` network-path reference.
A bare `host/path` or any other scheme is not a url to it, so name such tools in the allow-list of the tool itself.

The walk over the arguments is bounded (256 strings, depth 8). A call past either bound is **blocked** (it is too
large or too deep to judge), never judged on a part of it.
