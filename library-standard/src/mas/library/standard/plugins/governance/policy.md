<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# policy — GovernancePlugin + IngressGovernancePlugin

The default governance policy. A spec that lists no governance plugin runs it, built from the flat keys of
`spec.governance`, so those keys mean what they always meant:

```yaml
governance:
  - policy:
      gov_policy_profile: HITL_DESTRUCTIVE   # PERMISSIVE | BLOCK_DESTRUCTIVE | HITL_DESTRUCTIVE | LOG_ALL | MODIFY_DESTRUCTIVE | ...
      gov_block_destructive: true            # BLOCK_DESTRUCTIVE acts only when this is set
      gov_ingress_profile: RETRY_ON_ERROR    # PERMISSIVE | RETRY_ON_ERROR | BLOCK_ON_ERROR | SKIP_ON_ERROR
      hitl_on_tool: true                     # human review of every tool call
      policies:                              # declarative policies, evaluated at `tool_input`
        - name: no-rm
          trigger: {on: tool_input, tool: shell, condition: "arguments.cmd contains 'rm -rf'"}
          action: block
```

| Order of a tool call | Verdict |
|---|---|
| `hitl_on_tool` | HITL, policy name `hitl-on-tool` |
| first matching `policies` entry | its action, policy name = the entry's name |
| the profile | by `destructive` and the profile, policy name = the profile label (`block-destructive`, ...) |

The plugin is also the last rule of the ingress chain: an engine return no other ingress plugin took is judged by
`gov_ingress_profile`.

Only the `tool_input` trigger point exists; the policy is refused at load when it names another.
