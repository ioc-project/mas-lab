<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# slim — SLIM L7 link

| Field | Value |
|-------|-------|
| **ID** | `slim` |
| **Kind** | `layer` (a transport: the bottom layer of a chain) |
| **URN** | `mas.layer.slim` |
| **Implementation** | `SlimAgentComm` in `library_ioa.plugins.slim.agent_comm`; shared service `SlimService` in `library_ioa.plugins.slim.service`; byte streams `SlimPeer` / `SlimStream` in `library_ioa.plugins.slim.substrate`; tool transport `SlimCallTransport` in `library_ioa.plugins.slim.call` |
| **Extra** | `slim` of `library-ioa/` (`slim-bindings>=3.3.6,<4`, `slima2a==0.9.3`) |
| **Status** | Group tests use in-process fake bindings that route replies by app name, as a node does. Tests marked `slim` run against an in-process node from slim-bindings 3.x on a free loopback port; unicast and anycast sends return the peer's reply. |

`slim` is a transport layer. Declare the node as an infra row with
`url`, a three-part `identity` and `secret` SecretRef, and bind it in a
Flavour (`spec.bind.agent_comm`):

```yaml
# infra
kind: Application
metadata: {name: desk}
spec:
  endpoints:
    desk-node: {protocol: slim, url: "http://127.0.0.1:46357", identity: acme/lab/desk, secret: {secret: slim}}
---
# Flavour
kind: Flavour
metadata: {name: desk-slim}
spec:
  bind:
    agent_comm: [desk-node]
    usage: [connect, listen]
```

Every agent of the session rides that chain unless `bind.agents.<id>`
says otherwise. Each agent's name is `<identity>/<agent_id>`
(`agent_name`). ctl links every agent the Flavour serves here (`listen`)
so a peer that never sends can still receive. The chain gives every agent
its own `SlimAgentComm`; they share one `SlimService`
(`shared_service`), which holds the node connection actor. The chain
starts it before the first agent and closes it after the last; a link
never owns it, and a link built without that service is refused. The
layer params are `url`, `identity`, `secret`, `dev`, `timeout_s`,
`reply_timeout_s`, `auth_mode` (`shared_secret`, the default, or `scheme`)
and `max_message_size`, plus `scheme` and `scheme_params` for `auth_mode: scheme`; any other key is refused, and so is a secret under 32
bytes, a timeout that is not a positive number, or a size that is not a
positive integer, when the service is built.

### TLS with a private CA and a client certificate

For a node that needs one, set `tls_ca` (the CA certificate file), `tls_cert` and `tls_key` (the client
certificate and its key file) on the link. They are file paths in the spec and must exist. `tls_ca` can be set alone
(the link checks the node against a private CA); `tls_cert` and `tls_key` go together and need `tls_ca`. They need an
`https` url and are not for a link with `dev`. The link then trusts only that CA (not the system store) and
connects with TLS 1.3. This needs slim-bindings 3.5; with an older one the start says so. Without them the
link uses the system store and no client certificate, as before.

### Auth mode `scheme`

The identity of every app comes from an identity scheme instead of a shared secret. `scheme` names an
`identity_scheme` plugin and `scheme_params` are its params (a secret param is a SecretRef). The scheme must
implement `slim_identity()`, which returns a fresh slim-bindings `(IdentityProvider, IdentityVerifier)` pair for
one app; the link creates the app with `Service.create_app_with_custom_identity_async` (needs slim-bindings 3.5 or
later; with an older one the start says so). A scheme that cannot be built or gives no identity stops the start with its code and reason. `secret` is not allowed in this mode. The link knows nothing about the scheme.

The `agentbridge` scheme (a `did-key` plus the conventions of the AGNTCY agentbridge) provides the identity of that project: each agent is its own Ed25519 key, the
token is a self-issued DID-JWT bound to the app's session signing key, and the link admits the keys the
policy of the `identity` layer above the link lists (and the agent's own): the link asks the stack (`Layer.admission`), so the policy that checks messages checks connections too (see [Authorization](../../../../../docs/references/authorization.md)). With no identity layer and policy above the link, a scheme that admits any key refuses to start the app. A valid key outside the list is refused.

```yaml
endpoints:
  team-node:
    protocol: slim
    url: "https://slim.example:46357"
    identity: agntcy/agentbridge/<did-id>-a2a   # how agentbridge names an agent: its did:key without "did:key:"
    auth_mode: scheme
    scheme: agentbridge
    scheme_params:
      key: {secret: agent-key}                  # Ed25519 private key, PKCS#8 PEM
```

Every agent of one stack shares the stack's key, so they share one did.

With a protocol layer above it (for example `a2a-rpc`) and a turn to serve, the
stack gives the link its inbound chain (`serve`): that layer claims the app's
sessions, so this link runs no reader of its own. A connect-only agent has no
turn: the protocol layer starts no server and this link keeps its reader. With
no protocol layer the link calls the turn itself, as before.

On the node, a received frame names its sender by the three-part app
name, without the instance id. So each agent registers the app
`<org>/<ns>/<svc>.<agent_id>` (`acme/lab/mas.buyer`), and replies
route back to that agent. Each agent also subscribes to the bare
service `<org>/<ns>/<svc>`, which is what an anycast send targets.
Services and agent ids cannot contain `.` on SLIM: `mas` + `x.y` and
`mas.x` + `y` would be the same app name, and the bare service `mas.x`
would be the app name of agent `x` in `mas`. ctl refuses such a service or
agent id at bind time (`check_agent_id`), before anything connects. Several chains in one
process share one event loop, because slim-bindings keeps a single
global loop. A peer outside MAS Lab addresses an agent
by that app name.

The row holds a SecretRef. The plugin reveals it when it starts and never reads the environment. `dev` is off
unless set; it skip-verifies TLS on loopback HTTPS. HTTP is only
allowed on `127.0.0.1`, `localhost`, and `::1`; a url with a backslash,
a space, a control character, or credentials in it is refused, and the
scheme is `http` or `https`. Shared-secret auth
needs a value at least 32 bytes. Anyone who holds the shared secret
can register as any agent name on that node. `headers` on `send` or
`publish` travel in the envelope, as do the call id, parent-call id,
context id, and inform/ask intent. The stack adds a child
`traceparent` to every send. The authenticated session name is
the sender; a `sender` field in the payload is ignored.

A handler runs a whole turn, so each inbound request is served in a
worker thread, one session at a time in order. The handler can call
`send` to another agent, and a long turn does not stop the other agents
of the process. `timeout_s` (default 2) is the I/O timeout;
`reply_timeout_s` (default 120) is how long a send waits for the
peer's reply. A handler that calls `stop()` on its own link gets its
reply sent first.

Limits and failure. A send, a reply and a name are checked before they
reach the node: a task over `max_message_size`, a reply over it (plus a
64 KiB envelope allowance), and a target that is not a name (letters,
digits, `.`, `_`, `-`, parts split by `/`) are refused. Sends to one
target go one at a time, because they share a session and a second
request's reply could be read by the first. A send that gets no reply
drops its session, so a late reply cannot answer the next request. Every
call to the node has a deadline (`reply_timeout_s` plus four I/O
timeouts for a send); a call that times out or whose caller is cancelled
is cancelled on the loop too. A link with no turn (an agent this process only
sends from) refuses every request it receives (`the agent is not served on this link`). A link serves at most 32 inbound requests
at once and stops reading while it is full, so a fast peer waits on the
node. A start that fails half way closes its connection. After `MAX_READ_ERRORS` (5)
consecutive read failures (a read that only found nothing before its deadline is
not one; any other error is, a timeout included) the link drops the connection and
reconnects; a send waits for the new connection or `reply_timeout_s`. When a
protocol layer has claimed inbound, that reader is not running: a send still
reconnects, and if the RPC server stops the link reconnects and the layer starts a
new server. Stopping a link twice, or before it started, does nothing.

`library-ioa` already depends on `library-standard`. The SLIM
link uses the same comm helpers as `local-group` (`headers`, `names`,
`payload`, `send_context`, `capabilities`).

SLIM is two things people mix up. The **channel** is the link
(`SlimAgentComm`: send by name, anycast, groups). The **node** is what
the row's `url` and `secret` point at. An in-process fake is the
channel without a node. For A2A over SLIM, bind an `a2a-rpc` row above
the node row (`agent_comm: [desk-node, desk-a2a]`, where `desk-a2a` is a
`protocol: a2a-rpc` row); each send then travels as an A2A `SendMessage`
request inside the SLIM frame. `mas-ctl serve`
cannot host an agent on a SLIM chain. `--connect` stays `a2a://`
and `mcp://`.

`mas-slim listen` and `mas-slim send` join a node by hand, as one agent
on a one-layer `slim` chain. They read the secret from standard input or
`--secret-file`, never from the environment.

Declared groups and the Channel Manager. A spec declares groups (`communication.groups`); the word channel
only exists inside a link. `reconcile` (`mas.library.standard.lib.comm.group_control`) is the client of the
group control plane: it reads the channels and members the link or the Channel Manager reports and creates the
missing groups, invites and removes the difference and closes the dropped ones, keeping no copy, so a resume runs
it again from the spec alone and a second run changes nothing. The control plane is one small interface
(`create_channel`, `invite`, `remove`, `close_channel`, `members`, `channels`); `SlimAgentComm` has it.
Two backends do the same job at different moments, and they are different things:

- The **file backend** (`StaticChannelManager`, `mas-slim group-config --identity org/ns/svc --secret-file F
  --groups groups.yaml`) works offline, before the Channel Manager starts. `--groups` is a mapping of group to
  members or a MAS spec (its `spec.agency.groups`). It writes the manager's startup config (one channel per group,
  participants, `mls-enabled`, the secret as a `${file:F}` reference the manager reads byte for byte, so `F`
  holds no trailing newline) for `channel-manager --config-file`, and the manager creates the groups itself on
  startup, as unowned channels.
  The manager invites every participant before it serves and exits if one is not reachable, so it starts after
  the agents are on the node. It then refuses write calls: to change a group, regenerate the file and restart it.
  No command is sent and nothing is signed.
- The **`slimctl` backend** (`SlimctlChannelManager`, `mas-slim group-sync --identity org/ns/svc --groups
  groups.yaml --key admin.pem --audience org/ns/channel-manager`) sends commands to a Channel Manager that is
  already running without a `channels` list, for online updates, through the `slimctl channel-manager`
  subprocess. slimctl signs every change, so it needs the key and the audience and makes owned channels. It
  sends one command per participant and has no batch: a failure part way leaves the groups half applied, and the
  next `group-sync` finishes them. `--prune` also deletes the channels of the namespace the groups do not name.

A plaintext Channel Manager API off loopback is refused; give a CA file (`--ca-file`) to reach one over TLS.

## The substrate: one SLIM code path for every protocol

Every protocol that rides SLIM takes its bytes from one small module, `library_ioa.plugins.slim.substrate`.
Only that module, the actor and the node service import `slim_bindings`; a protocol layer (send, MCP, and later
OTLP and HITL) does not. The substrate knows no framing: a stream carries whole messages.

| Name | What it does |
|------|--------------|
| `SlimPeer(service, name=..., max_message_size=...)` | One app on the node, over the stack's shared `SlimService`. |
| `await peer.astart()` / `await peer.astop()` | Connect, create the app and subscribe its name; close the connection. They run on the SLIM loop (`peer.start()` / `peer.stop()` from a sync thread). |
| `await peer.aopen("org/ns/name")` | A `SlimStream` to a named peer: sets the route, opens a point-to-point session, retries a bounded number of times. A peer that never answers is `AgentCommError("no peer answers to ...")`. |
| `await peer.aaccept(timeout)` | The next `SlimStream` a peer opened to this app. |
| `await stream.asend(bytes)` | Publish one message. Over `max_message_size` is refused before it reaches the node. |
| `await stream.areceive(timeout)` | The next message as a `SlimFrame(payload, source)`. Nothing within `timeout` seconds is a `SlimBindingError` of kind `idle_timeout`; a message over the limit is `FrameTooLarge`. |
| `await stream.aclose()` | Close the session. Safe to call twice. |

Every method can be awaited from any event loop: the call runs on the one loop slim-bindings allows and waits at
most its timeout plus the I/O margin. The end that answers a session replies to the last message it received.
Errors are `AgentCommError`, with a fixed text for what the bindings raised (it never echoes the secret).

The `slim` link is built on it: `SlimAgentComm` creates its app through a `SlimPeer` and sends each request, and
reads its reply, on a `SlimStream`. Group channels and the inbound reader still use the app directly.

## MCP over SLIM

A tool server on a SLIM node is a tool-server row whose `url` is the server's SLIM name. The row's `slim` block says
how this client joins the node; it is the params of the `slim` layer above, so the secret is a reference:

```yaml
apiVersion: infra/v1
kind: ToolServerRegistry
metadata: {name: calc-over-slim}
spec:
  tool_servers:
    - id: calc
      protocol: mcp
      url: slim://acme/lab/calc
      slim:
        url: http://127.0.0.1:46357
        identity: acme/lab/agent
        secret: {secret: slim}
```

The url picks the layers under MCP, as it does for `protocol: openai`:

| `url` of the row | Layers (bottom first) | Notes |
|------------------|-----------------------|-------|
| `https://host/mcp`, or `http://` on loopback | `[http, mcp]` | `headers` and `timeout` go to `http`. |
| `slim://<org>/<ns>/<name>` | `[slim, mcp]` | Needs the `slim` block. `<org>/<ns>/<name>` is the three-part name the server registered on the node. |
| no url, a `command` | `mcp` over stdio | No transport layer. |

The client app is named `<identity>/<row id>`. The node connection starts with the first MCP call and stops with
the provider. Each MCP session opens its own SLIM session to the server, and each MCP message is one JSON-RPC message
in one SLIM message, the framing of the `slim-mcp` package, so a server that package runs answers this client. A
row with a `slim://` url and no `slim` block is refused when the provider is built, and so are a short secret
and a pipeline layer that needs an http transport.

MCP does not use the `slim-mcp` package itself. That package pins `mcp==1.26.0` and `slim-bindings~=1.4`, and this
library needs `mcp>=2.2` and `slim-bindings>=3.3.6`, so the two cannot be installed together; its client also
starts its own global SLIM service instead of sharing the stack's node connection. Only its framing is used.

### Starting a node: the `slim-node` service

You install the extra: `pip install 'mas-lab-library-ioa[slim]'`. Nothing starts a node for you unless a
`ServiceBundle` (or a `kind: process` fixture) names one. With the extra installed,
`python -m library_ioa.plugins.slim.node --listen 127.0.0.1:46357` runs a node as its own process until SIGTERM
or SIGINT. A plain (insecure) node is only allowed on a loopback address; any other address needs `--tls-cert` and
`--tls-key`. The node has no secret of its own: agents join it with the row's shared `secret`.

The same node is the service provider `slim-node` (`mas.service.slim_node`, `SlimNodeProvider` in
`library_ioa.plugins.slim.node_service`), so a bundle can start and stop it with the other services:

```yaml
apiVersion: infra/v1
kind: ServiceBundle
metadata: {name: slim}
spec:
  services:
    node:
      backend: slim-node
      command: [python, -m, library_ioa.plugins.slim.node, --listen, "127.0.0.1:46357"]
      health_check: {url: "tcp://127.0.0.1:46357", timeout: 15}   # the node is probed by TCP connect; the url only turns the probe on
```

A bundle service has no port field, so it names the node's `command`; the provider reads the probe address from its
`--listen`. A `slim-node` service with neither a command nor a port is refused. For a free port per run, use a process
fixture (`command: [python, -m, library_ioa.plugins.slim.node, --listen, "127.0.0.1:{port}"]`, `port: auto`) and name it
in a scenario's infra file as `url: ${fixture.<name>.url}`. See
[Service bundles](../../../../../docs/manifests/infra.md#service-bundles).

To start a local node in Docker, see
[tutorial 7, step 3](../../../../../docs/tutorials/07-slim-link/README.md#step-3-swap-the-medium-for-a-slim-node).

### Groups on the channel manager: the `slim-channels` hook

`slim-channels` is a [lifecycle hook](../../../../../docs/references/lifecycle-hooks.md). It makes the SLIM channel
manager know the agents a run exposes, by running `slimctl channel-manager`.

**What you declare.** A `LifecycleHook` row with the plugin and the channel manager's details. The owner key is a
secret reference; the hook writes it to a private file for the length of one call and deletes it.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: slim-groups}
spec:
  hooks:
    - id: group
      plugin: slim-channels
      params:
        server: 127.0.0.1:10356               # channel manager endpoint
        audience: acme/prod/channel-manager   # its SLIM name
        owner_key: {secret: slim-owner-key}   # Ed25519 key, PKCS#8 PEM
        # channel: acme/prod/team             # default: <org>/<ns>/<MAS name> of the agents' SLIM names
        # participants: [acme/prod/x]         # replaces the derived list; handled on run.started / run.ended
        # slimctl: /opt/bin/slimctl           # default: slimctl on PATH
        # config: /etc/slimctl.yaml           # a slimctl config (put basic auth there; never in argv)
        # tls: {ca_file: ca.pem, cert_file: c.pem, key_file: k.pem}
```

**What runs.** On `agent.opened` the hook creates the channel when `list-channels` does not show it, then adds the
agent (as `<org>/<ns>/<identity app>.<agent>`, the name a node gives it) when `list-participants` does not show it.
On `agent.closed` it removes the agent, and deletes the channel when nobody is left. A repeat is a no-op, and so
is a close of something missing. A MAS with fewer than two SLIM agents needs no group and the hook does nothing.
`mas-ctl validate --infra-ref` reports an agent whose chain has no SLIM address. A failing `slimctl` raises; the
row's `on_error` decides what happens. Errors show the subcommand and the exit code, never the tool's output.

**Which `slimctl` commands this uses.** Confirmed in the SLIM documentation: `slimctl channel-manager` with
`create-channel`, `delete-channel`, `add-participant`, `delete-participant`, `list-channels`, `list-participants`;
the flags `--server`, `--timeout`, `--config`, `--tls.*`, `--key`, `--audience`. Not documented: what the commands
print for `list-participants` (the hook takes any `org/ns/app` name in the output as a participant), and what a
duplicate create or add returns (the hook reads first, so it does not depend on it). Not used: `slimctl` has no
documented command to add or remove a route or a connection (only `controller route list`, `node route list`,
`connection list`), and `--basic-auth-creds` would put a password in the process list, so use `config`.

**What stays manual.** Running a node (the `slim-node` service above, or your own) and the controller and channel
manager, their config, and the owner key.

Rows and Flavour: [Rows a Flavour binds](../../../../../docs/manifests/infra.md#rows-a-flavour-binds).

## Compatibility

- **Origin.** SLIM is the AGNTCY secure low-latency interactive messaging node. The `slim` layer is a client of it.
- **Wrapped.** The connection, sessions, groups and (for `auth_mode: scheme` and TLS) the custom identity and
  `TlsClientConfig` are `slim-bindings` (locked 3.5.0; extra `slim` allows `>=3.3.6,<4`, `scheme` and TLS need
  3.5). The A2A slimrpc binding is `slima2a` 0.9.3. The Channel Manager is driven through the `slimctl` subprocess.
- **Ours.** Agent naming (`org/ns/name`, the `x.mas.*` labels), groups, the inbox, the Channel Manager startup
  config file (a small writer of that file's format), the substrate (`SlimPeer`, `SlimStream`) over `slim-bindings`,
  and the JSON-RPC framing of MCP over SLIM, written to match the `slim-mcp` package's frames (that package is not
  installed: its pins conflict with this library's). The `slim-node` service runs the `slim-bindings` server in its
  own process.
- **Pinned.** `slim-bindings` and `slima2a` as above. The SLIM node and `slimctl` versions are not pinned.
- **Conformance run.** The `slim` pytest marker runs an in-process node from slim-bindings. The `scheme` and TLS
  tests, and the live ones, need slim-bindings 3.5 and `slimctl`; they skip otherwise (in the shared venv, which has
  slim-bindings 3.3.9 and no `slimctl`). No SLIM conformance suite is known.
- **Not verified.** The `slimctl` and Channel Manager config formats against a running Channel Manager, in this
  branch's environment.
