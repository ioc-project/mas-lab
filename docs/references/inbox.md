<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# The agent inbox

The **inbox** is the host queue of messages waiting for an agent. The **receive API** is the plugin, named by
`spec.communication.receive_api`, that decides what happens to each message that arrives: it is the receiving
half of the [send API](../manifests/agent.md#send-api). The default is `on-delegation`: a call starts a turn, and
a second call waits instead of failing busy. `inbox`, `priority`, `hybrid`, `tool` and `forward` are the other
plugins.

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
receive API plugin and checkpointed state are the agent's own. A sender's link finds the recipient's host and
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

## Receive API

Each incoming message gets one **decision** from the plugin (`decide(envelope, inbox, agent)`), an action of a
closed set. The host applies it and keeps the invariants below whatever the plugin chooses.

| Action | Effect |
| --- | --- |
| `drop` | not for this agent; the sender gets `dropped` |
| `decline(reason)` | refused; the sender gets a `Declined` error with the reason (a group task shows `[send] declined: <reason>`) |
| `queue(at)` | wait in the inbox at `tail` (default), `head` or an index |
| `start` | run a turn in a new context now; the caller of a task waits for the reply |
| `steer` | inject into the running turn (when none runs, the message starts a turn) |
| `forward(address)` | pass to another agent, as sent by its own sender; the caller gets that agent's answer. A message is passed on at most 8 times |

The intent of the message is advisory: the plugin may follow it, ignore it or decide by anything in the envelope.
The default decision (`ReceiveBase.decide`) follows the intent as the plugins below always did, from small hooks:
`admit` (drop or refuse), `waits` (does a caller wait), `place` (where a waiting message goes) and `when_busy`.
A plugin overrides either the hooks or `decide`.

| Plugin | What it does |
| --- | --- |
| `on-delegation` (default) | a delegation, user turn, or idle inform (the old in-process send). Mail that arrives during a turn waits and is concatenated onto the next received message |
| `inbox` | a waiting message. A worker takes a batch, runs one turn, loops until empty |
| `priority` | `inbox` with a priority queue: a waiting message goes ahead of the ones with a lower `x.priority` (`field` param; equal ranks keep arrival order) |
| `forward` | a dispatcher without a model: passes what arrives (or the `intents` it names) to the agent `to` |
| `hybrid` | on-delegation plus a wake on queued messages matching `channel`, `intent`, or a field |
| `tool` | never. The model reads with `read_inbox` and `peek_inbox` |

Options: `limit` (64), `overflow` (`reject`, `drop_oldest`, `drop_newest`),
`merge` (`concat`, `per_message`, `latest`), `batch_window_s`, `when_busy`
(`queue`, `busy` raises `PeerBusy`, `inject`, `drop`), `when_waiting` (`decline`, the default, or `queue`: what
happens to a call that reaches an agent whose own call is unanswered, see Cycles below). A queued message
whose turn fails is reported to its sending agent as an `inform` that starts with `[failed]`. Unknown values fail
`mas-ctl validate`.

```yaml
spec:
  design_pattern: react
  communication:
    receive_api:
      type: inbox
      params: {merge: concat, limit: 64, when_busy: queue}
```

Absent `communication.receive_api` is the registered `on-delegation` plugin. Compile always writes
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

### A message while the agent is busy

A message from another agent that arrives while the agent runs a turn follows `when_busy`: `queue` waits behind the
running turn (the default), `inject` puts the text into the running turn, `busy` answers the caller with `PeerBusy`,
`drop` discards it. The user's input to the entry agent does not go through `when_busy`: it waits for the running
turn. A steer is not a request: it is injected into the running turn, or starts a turn when none runs.

### A turn later

A turn can ask for another turn of its agent later (`EmitClientResponse.wake_after_s`). The inbox puts a message from
the agent to itself (`[wake-up]`) in its queue when it is due, unless a later turn end cancels or replaces it. A pending
wake-up keeps the inbox busy, and the checkpoint keeps its due time. A `hybrid` filter never holds a wake-up back. A
pattern that asks for wake-ups says so on its card (`needs: {receive_api: [inbox, hybrid]}`), and an agent that cannot
meet it is refused at validate and load. See [wake-ups](../design/wake-up.md).

## Across processes

Each agent has its own host, in whatever process it runs; a message crosses over SLIM (or the local group)
as one frame carrying the envelope: `session`, `id`, `fields` and `headers`.

- **Session.** A SLIM link bound to a session refuses a frame of another one (I3);
  a link with no session serves any.
- **Fields.** The caller's `fields` travel on the wire (point to point and
  channel) and pass the same bounds on arrival.
- **Contexts and cycles.** A context id is the activation token of a turn. An agent runs one turn at a time in each
  context id; different contexts run side by side, each on its own instance of the agent, as two users of one agent
  would. A delegation (intent `task`) opens a context of its own at the peer, the same one each time the same agent
  delegates to the same peer from the same context; `ask`, `inform` and `publish` keep the sender's context; with no
  context id the agent's default context is used. A second message for a busy context waits in the queue
  (`when_busy: queue`). An agent that sent a call and waits for its answer is in a waiting state, kept on its own host
  and per context. A call into that context is declined at once with `busy waiting` (`when_waiting: decline`, the
  default; `queue` lets it wait, and then a cycle waits for ever). A delegation that comes back to its starter is
  another context, so it runs. Nothing about the wait travels on the message, so it holds whichever process each
  agent is in. An echo between agents that nothing waits on is ended by the `turn_end` bound (`max_turns`, `max_s`).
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

A token ring is a receive API plugin whose `activate` requires
`fields["x.ring.token"]` and whose turn ends by sending the token to the next
address:

```yaml
spec:
  communication:
    receive_api:
      type: hybrid
      params: {field: x.ring.token}
```

## Tools

`delegate_to_<id>` is unchanged. `reply(text)` is listed only when the agent names `inbox`, `hybrid` or
`tool`: with `on-delegation` (the default) the model gets no new tool. With `receive_api: tool`, the model
also gets `read_inbox(n)` and `peek_inbox()`.

To tell a group something, the agent sends to the group name with intent `publish` (the `send` send API, see
[Send API](../manifests/agent.md#send-api)): the message goes through the same link as any send, and puts one
item in the inbox of each member the agent can reach. A `publish` is queued and does not start a turn; the
receiver's receive API plugin decides when the agent reads it.

A run with `inbox` or `hybrid` ends when those inboxes are quiet (no pending
message, no turn running). If they never drain, the run fails. On-delegation
leftover inform does not hold the run. Call-and-return that would wait in a
circle fails at once with `busy waiting`: a call into a context whose turn waits for the answer of a call it sent
is refused (see Contexts and cycles). Each agent keeps only its own mark, so this holds across processes.
