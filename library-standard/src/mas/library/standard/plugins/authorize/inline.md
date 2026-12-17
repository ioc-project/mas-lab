<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# inline — a team written in the policy row

| Field | Value |
|-------|--------|
| **ID** | `inline` |
| **Type** | `team_source` |
| **URN** | `mas.team_source.inline` |
| **Implementation** | `InlineTeams` in `mas.library.standard.plugins.authorize.sources` |
| **Parameters** | `teams`: a map of team name to member ids |

```yaml
policies:
  - id: desk
    provider: team
    params: {team: desk, source: inline, source_params: {teams: {desk: [did:key:z6Mk...]}}}
```

For small teams and tests. A team that is kept somewhere else is read by a `team_source` plugin of its own. See [Authorization](../../../../../../../docs/references/authorization.md).
