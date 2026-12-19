<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# a2a (agent_comm) — the A2A SDK client at a url

| Field | Value |
|-------|--------|
| **ID** | `a2a` |
| **Kind** | `agent_comm` (a link: the bottom of a chain or an `agent_comm/stack`) |
| **URN** | `mas.agent_comm.a2a` |
| **Implementation** | `A2AAgentComm` in `library_ioa.plugins.a2a.agent_comm` |
| **Manifest keys** | an agent-keyed Application row `{protocol: a2a, url}` (`--connect NAME=a2a://...`); a Flavour chain of one A2A server row, `bind.agents.<id>.agent_comm: [outage-server]` |

Sends each delegation as an A2A `SendMessage` to the server at `url`
(`headers`, `timeout` are its other params) through the A2A SDK client,
and returns the agent's reply. It honours the `task` intent only. The per-send
`headers` (`traceparent`, `tracestate`, `baggage`) go on that call's HTTP request,
merged over the row's static `headers`; a framing header (`host`, `content-length`, ...) raises.

A SecretRef header goes only to the origin (scheme, host, port) of `url`, over
https unless the host is loopback. The agent card names the interface urls the
client then posts to; a request to another origin is refused, naming both
origins. List an origin the card may name in `allowed_origins` to send the
header there too.

Carried state (a table's state that travels with a message, see
[verify](../../../../../docs/references/verify.md)) is off by default: the link claims neither `carries` nor
`negotiate`, and a send with carried state is refused before it leaves. Set `carried_state: true` in the deployment to
use the carried-state extension (`https://w3id.org/mas/ext/carried-state/v1`): the link settles the profile from the
peer's agent card (`capabilities.extensions`), puts the offer, the fields and the signature in the message metadata
under the extension's keys, and names the extension in `A2A-Extensions`. With `signed_only: true` (the default once `carried_state` is on) the link sends carried state only when the negotiated
hop is signed; `signed_only: false` allows an unsigned hop for fields the receiving table treats as unverified. The receiving side refuses carried keys that
the request did not activate. `library_ioa.plugins.a2a.carried_state` maps these places and nothing else; the contract
is `mas.runtime.boundary.agentcomm.carried`, which knows no protocol.

`a2a` is this link, a transport, so it is only the bottom of a chain. The layer
that runs A2A over a SLIM node is a different id,
[`a2a-rpc`](a2a-rpc.md): the same SDK on the `slimrpc` binding. A link like this one reaches
one agent at its own url and shares nothing across agents (it is
no `ChainMember`, so `is_direct_link` holds), so a chain of that one row is the released direct path,
the same as an agent-keyed row: ctl writes it as the agent's row, and
`usage: listen` serves the agent at that url through the `a2a` exposure.

[A2A internals](../../../../../docs/a2a/developer.md),
[Communication stack](../../../../../docs/references/comm-stack.md#stack).
