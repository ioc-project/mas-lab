<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# agentbridge-task (stack layer) — the task header of the AGNTCY agentbridge

| Field | Value |
|-------|--------|
| **ID** | `agentbridge-task` |
| **Kind** | `layer` (a protocol layer: above the identity layer, never at the bottom) |
| **URN** | `mas.layer.agentbridge-task` |
| **Implementation** | `AgentbridgeTaskLayer` in `library_ioa.plugins.agentbridge.task` |
| **Manifest keys** | an infra row `{protocol: agentbridge-task, pattern: Development}` that a Flavour binds above the `identity` row: `bind.agent_comm: [desk-node, desk-a2a, desk-identity, desk-task]` |

A tiny example. The agentbridge sends a task as a header and a body, inside the signed envelope:

```text
task_id: 7f3c
pattern: Development
epoch: 0
body:
Summarise the incident.
```

An agent that runs behind the agentbridge adapter is handed only `Summarise the incident.`; the adapter cuts the header
off. This layer does both halves, so a native agent can talk to the agentbridge and be talked to by it:

| Side | What the layer does |
|------|---------------------|
| Send | The text becomes the header and the text. The three fields are, in this order: the send's fields `x.agentbridge.task_id`, `x.agentbridge.pattern`, `x.agentbridge.epoch` (taken out of the fields), else the layer params, else the send's context id (the task id only). With no task id or no pattern the send is refused (`StackError`) and nothing goes down. |
| Receive | After the identity layer verified the message, the credential layer (`POLIS-VP/1`, see below) is dropped if there is one. Then the text is cut as the agentbridge listener cuts it, at the first `\nbody:\n`: if what is before starts with `task_id: ` and ends with a `pattern: ` line and an `epoch: ` line, the agent gets the body and the three fields are in the message fields under the three names above (the host keeps them: `x.<owner>.<name>`). Any other text passes unchanged: no error, no fields. A field of those names that came with the message is dropped first, so only a header the layer read can set one. |
| Replies | Unchanged. The agentbridge listener hands its harness the whole text when there is no header, so none is written on a reply. |

The pattern and the epoch are read from the end of the header, so a task id may hold line breaks, as the Rust sender lets
it. A task id that holds the line that ends the header (`\nbody:` at its end or `\nbody:\n` inside) cannot be read back,
and is refused on send.

### The credential layer

When a listener has a credential gate, the agentbridge sender puts `POLIS-VP/1\nvp_token: <token>\n\n` between the binding
and the task (the order inside the seal is: binding, credential layer, task). The listener splits it off first, with or
without a gate, so the token never reaches the model, and refuses a layer that is cut, empty, longer than 8192 bytes or
not text. This layer does the same on receive and drops the token unread: it has no credential gate, so the token is
**not verified** here. A bad layer fails the message (`StackError`, the agent never runs). The binding (outside the
credential layer) is read by the [`agentbridge` identity scheme](../identity/agentbridge.md), not here. This layer does not
send a credential layer.

| Param | Meaning |
|-------|---------|
| `pattern` | The class of the task, letters only. The agentbridge writes the Rust `Debug` name of its `PatternKind`: `Preference`, `Cascade`, `Resource`, `Development`, `Unmapped` (not a closed list for this layer: the agentbridge adds classes). Optional; a send with neither this nor `x.agentbridge.pattern` is refused. |
| `epoch` | A whole number from 0 to 2^64 - 1 (a Rust `u64`). Default 0. |

The params are checked by `PARAMS_SCHEMA`; a param it does not name is refused. The header is checked by
`HEADER_SCHEMA`, on write and on read: a task id is one non-empty line, a pattern letters, an epoch a `u64`. Nothing
else is bounded: a longer task id is a longer header.

## Where it sits

Above the identity layer, so the header is inside what the seal signs. The stack orders layers by their priority, not
by the order a Flavour lists them: this layer has priority 20 and `identity` 10, so it is outside identity wherever the
row is written. It does not need an identity layer: without one it writes and reads the same text header, but the
fields are then only what the sender wrote. The row says `recommends_below: [identity]`, so a chain without an identity
layer binds, and the `mas-ctl compile` header shows one advice line.

```yaml
bind: {agent_comm: [desk-node, desk-a2a, desk-identity, desk-task]}   # slim, a2a-rpc, identity, agentbridge-task
```

On receive the identity layer verifies and opens the seal first, then this layer reads the text, so the fields are as
trustworthy as the sender's key. Without an identity layer below, nobody has verified the text and the fields are only
what the sender wrote. Nothing refuses that chain: the layer contract has no way for a layer to require another one,
and none was added for this.

## Compatibility

- **Origin.** The AGNTCY agentbridge, a Rust project: <https://github.com/a2aproject/agentbridge>, commit
  `f064e8df01d3a816d59b2a9d4f5ca5e760540c8f` (main, past the latest release tag `agntcy-agentbridge-cli-v0.9.0`), and
  polis (<https://github.com/a2aproject/polis>) commit `97f24d51e0d50def1b273817186f921b4cee5274` for the credential layer.
  The release the twin runs, `agntcy-agentbridge-cli-v0.8.2` (commit `f58ee60884fc58188ed71ccb713867ca2c167407`), was read
  for the header and has the same `render_task_message` and the same cut.
- **What is read from it.** Send: `render_task_message` in `crates/agentbridge_mas/src/experiments/mod.rs`
  (`task_id: {}\npattern: {:?}\nepoch: {}\nbody:\n{}`; `{:?}` is the `Debug` name of `PatternKind` in
  `crates/agentbridge_mas/src/types.rs`: `Preference`, `Cascade`, `Resource`, `Development`, `Unmapped`; the epoch is a
  `u64`, the task id a `String`). Receive: the `split_once("\nbody:\n")` in
  `crates/agentbridge_cli/src/commands/register.rs` and `crates/agentbridge/src/owner_intake.rs`, after the seal is
  verified and after `split_vp` (`crates/polis_identity/src/vp_layer.rs`; the 8192 byte cap is `VP_MAX_BYTES` in
  `crates/polis_did/src/lib.rs`).
- **A convention, not a specification.** The format is what the code does. The render side lives in an experiments
  module, not in a published wire specification, and no conformance suite is known. It may change between releases.
- **Verified against the real Rust code.** `tests/rust/agentbridge_task.rs` holds the functions above copied without
  change (the types around them are stubs) and builds with `rustc`. The test `test_against_the_rust_functions` runs, in
  both directions, every `PatternKind`, task ids with line breaks, an empty one, a 5000 character one and non-ASCII, epochs 0, 3 and
  `u64::MAX`, and bodies that contain `body:` lines or a whole other header: what Rust renders is what this layer writes
  and reads, and the body Rust cuts from what this layer writes is the body it was given. Another test compares the
  Rust receiver and this layer on 20 odd texts (credential layers made by `wrap_vp`, cut ones, texts with no header): Rust
  refuses exactly what this layer refuses. The golden texts in `test_agentbridge_task_layer.py` were made by those
  functions. Not run against the whole crates (they pull in the SLIM and A2A stacks), so nothing of the executor, the
  seal or the network is exercised by Rust here.
- **A real chain.** `test_a_real_chain_over_a_local_slim_node_in_both_directions` runs `slim`, `a2a-rpc`, `identity` (the
  `agentbridge` scheme, sealed to the peer) and this layer for two agents with their own keys over an in-process SLIM node,
  one send each way: each agent's inbox gets the body and the three fields.
- **Differences.** The Rust receiver cuts at the first `\nbody:\n` of any text and keeps the whole text when there is
  none; this layer cuts only a text whose start has the header shape (and passes anything else, a text with only a
  `body:` line included, unchanged), so no field is invented from a text that is not a task. The listener reads no
  field of the header, it only cuts. The Rust sender renders a body that is not UTF-8 lossily; this layer works on text.
  The `x.agentbridge.*` fields are ours: the agentbridge has no such names. A credential token is dropped, not checked.
- **Reimplemented, and why.** agentbridge is Rust and no Python SDK of it is known (not verified that none exists), so
  there is nothing to wrap. The identity half (the seal, the binding) is the [`agentbridge` identity
  scheme](../identity/agentbridge.md).
- **Kit.** The layer passes the `framing_layer` kit (`mas-ctl verify --plugin framing_layer agentbridge-task`).
- **Not verified.** Interop with a running agentbridge (the listener or the sender binary, a task captured from it):
  nothing was run against a live process, by design (no tenant, node or shared system was contacted). That a credential
  token is accepted by a credential gate. Which version of the agentbridge a given deployment runs beyond the two
  commits above.
