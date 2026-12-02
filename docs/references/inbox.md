<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# The agent inbox

The **inbox** is the host queue of messages waiting for an agent. **Activation**
is the agent-spec attribute that says what wakes the design pattern. The
default is `on-delegation`: a call starts a turn, and a second call waits
instead of failing busy. `inbox`, `hybrid`, and `tool` are the other plugins.

The kernel stays a Mealy machine. The inbox sits in front of
`UserInputReceived` and `OperatorSteerReceived`. It adds no kernel symbol.

## Envelope

A message is a small typed core plus one open `fields` map:

| Field | Set by | Meaning |
| --- | --- | --- |
| `id`, `session`, `sender`, `recipient`, `sent_at` | the link | identity; a caller cannot forge them |
| `body` | the caller | text, size-bounded |
| `fields` | the caller | reserved keys plus `x.<owner>.<name>` |
| `headers` | the hop | trace context |

Reserved `fields` keys: `channel`, `intent` (`task`, `ask`, `inform`,
`publish`, `steer`), `reply_to`, `in_reply_to`, `ttl_s`. A `fields` entry
named like a link-set attribute is ignored.

The session is part of the message and of the inbox key `(agent, session)`.
The agent in that key is the MAS agent id. The host refuses a message whose
session is not open, except a server agent which may open a conversation.
Each agent owns its host: one per agent and session, made with the agent, and its queue, resend window,
activation plugin and checkpointed state are the agent's own. A sender's link finds the recipient's host and
puts the message there; nothing is queued in a host shared by the session.

## Where the sender comes from

The structured `sender` is what the transport knows, never what the body says. A label
the sender wrote in the text is stripped and rebuilt from the structured sender.

| Path | Sender | Message id |
| --- | --- | --- |
| in-process, local group | the sending link's agent id | the send's `message_id`, else minted by the sender |
| SLIM, point to point and channel | the source of the frame as the SLIM node reports it (the `sender` key of the frame is ignored) | the frame's `id` (set by `message_id`, else a fresh one) |
| A2A over HTTP | the admitted caller (the table name for its token, or the verified owner); none without admission | the A2A `message_id` of the request |

The agent's inbox item carries `sender`, `intent`, `id`, `session`, `channel`, `fields` and the
correlation ids; the turn that starts from it sees them through the session ingress.

A bridge (A2A to SLIM, local group to SLIM) is an agent: it receives the message and sends a
new one under its own identity. The next agent sees the bridge as `sender`, and the original
sender, message id and intent are lost unless the bridge copies them into the body.

## Activation

| Plugin | What wakes the pattern |
| --- | --- |
| `on-delegation` (default) | a delegation, user turn, or idle inform (the old in-process send). Mail that arrives during a turn waits and is concatenated onto the next received message |
| `inbox` | a waiting message. A worker takes a batch, runs one turn, loops until empty |
| `hybrid` | on-delegation plus a wake on queued messages matching `channel`, `intent`, or a field |
| `tool` | never. The model reads with `read_inbox` and `peek_inbox` |

Options: `limit` (64), `overflow` (`reject`, `drop_oldest`, `drop_newest`),
`merge` (`concat`, `per_message`, `latest`), `batch_window_s`, `when_busy`
(`queue`, `busy` raises `PeerBusy`, `inject`, `drop`). Unknown values fail
`mas-ctl validate`.

```yaml
spec:
  design_pattern: react
  activation:
    type: inbox
    params: {merge: concat, limit: 64, when_busy: queue}
```

Absent `activation:` is the registered `on-delegation` plugin. Compile always writes
`{type: on-delegation, params: {when_busy: queue}}`. `inbox` and `hybrid` fill
the same `when_busy: queue`. `tool` only accepts `queue` (the model must be able
to read). `when_busy: busy` answers a waiting call with `PeerBusy`; an inform
still queues. A user's own
`run_turn` on a busy session still raises `SessionBusy`.

## Host invariants

The host enforces these whatever the plugin does:

| | |
| --- | --- |
| I1 | one turn at a time per agent and session |
| I2 | every `put` ends delivered, dropped, refused, or still pending |
| I3 | `env.session` is an open session, else refused |
| I4 | link-set identity wins; a forged `fields` name is ignored |
| I5 | queue, envelope, fields, and render size bounds |
| I6 | a checkpoint neither duplicates nor loses a queued message |

A plugin may still starve, duplicate, or garble content inside those counters.

## Across processes

Each agent has its own host, in whatever process it runs; a message crosses over SLIM (or the local group)
as one frame carrying the envelope: `session`, `id`, `fields`, `headers` and
`wait_path`.

- **Session.** A SLIM link bound to a session refuses a frame of another one (I3);
  a link with no session serves any.
- **Fields.** The caller's `fields` travel on the wire (point to point and
  channel) and pass the same bounds on arrival.
- **Cycles.** `wait_path` lists the agents whose turns wait, one inside the other,
  on this message. A call to an agent on the path fails at once with `circular
  wait`, whichever process it is in. Inside one process the host also keeps a
  waits-for graph, which catches cycles between independent chains.
- **Resends.** A message whose id the host already took (same session, sender and
  recipient) is not delivered again: it gets the first one's result (a call's
  reply, an acknowledgement for an asynchronous message) and waits for it when the
  first is still running. A message that failed is forgotten, so its retry runs. The
  window is the last 4096 ids, in memory only. A message with no id is not
  deduplicated: every delivery of it runs (an id a link mints per send does not make a resend recognizable; the caller fixes `message_id` to retry). A2A over HTTP applies the same rule to
  its `message_id`, per caller and conversation.
- **Quiet.** `host.stats()` gives `quiet`, `sent` and `received`; `quiet_across`
  is true when every host is idle and every message put on a transport has
  arrived.
- **Channels.** A SLIM channel message also enters the inbox of each member's
  agent, as an `inform` with its `channel`.
- **Checkpoints.** The inbox is checkpointed with the session. Messages on a
  transport at that moment are not: delivery of asynchronous messages is at most
  once across a crash, and there is no durable outbox.
- **Group post.** A post reaches every member that has room before any is
  delivered; a member refusing later does not hide the message from the others
  and the error names who refused.

## Petri reading

The inbox is a place, a message a token, a turn a transition that consumes a
batch (`take`) and produces sends. `peek_inbox` is a read arc. Several agents
run at once; one turn at a time is per agent.

A token ring is an activation plugin whose `activate` requires
`fields["x.ring.token"]` and whose turn ends by sending the token to the next
address:

```yaml
spec:
  activation:
    type: hybrid
    params: {field: x.ring.token}
```

## Tools

`delegate_to_<id>` is unchanged. `post(group, text, fields?)` and `reply(text)`
are listed only when the agent names `inbox`, `hybrid` or `tool`: with
`on-delegation` (the default) the model gets no new tool. They reach declared groups only: the groups in the agent's `spec.communication.groups` that it is a member of (the same list a `send` to a group name uses; `mas-ctl` writes it from `spec.agency.groups`, `count` groups and topology groups, see [agent.md](../manifests/agent.md#sending-to-a-group)). `post` puts one item in the inbox of every other member, whatever the link. `fields` from
a model is limited to `x.*` keys. With `activation: tool`, the model also gets
`read_inbox(n)` and `peek_inbox()`.

A run with `inbox` or `hybrid` ends when those inboxes are quiet (no pending
message, no turn running). If they never drain, the run fails. On-delegation
leftover inform does not hold the run. Call-and-return that would wait in a
circle fails at once with `circular wait`.
