<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Ids: session, context, trace, turn, task

MAS Lab uses several ids that look alike. This page says what each one names, where it is made, what state hangs on
it, and how it travels. Design background: `docs/design/activation-state.md`.

## The model in four lines

- A **request** is one user input and everything it causes. Its id is the **trace id**.
- A **conversation slot** is the place where one agent keeps its state for one conversation. Its id is the
  **context id**. The inbox runs one turn at a time in each slot, and each slot has its own agent instance and memory.
- A **hop** is the work of one agent for one request: one **turn** at one agent. Over A2A a hop is an A2A **task**.
- A **session** is one run of the MAS (one chat, one benchmark item). Slots, queues and checkpoints live inside it.

```
session  ─┬─ request (trace id) ─── turns at agents (hops)
          └─ slots (agent, context id) ─── inbox queue, instance, memory, activation state
```

## The ids

| Id | What it names | Made by | Where it is used |
|---|---|---|---|
| **session id** | one MAS run | the entry point: `SessionController`, `mas_session`, `SessionManager`, an A2A listener (one for its life), a benchmark run (fresh per item) | inbox key `(agent, session)`, queues and locks, checkpoints and forks, obs `session_id` |
| **context id** | one conversation slot of one agent | a user turn has none (`""`). A delegation (`task`) mints `ctx-<sha256(parent, sender, recipient)[:12]>`. Other intents keep the sender's. A2A: the `contextId` is the context id; an authenticated caller's is put behind the caller (`conversation_id`), and the A2A layer makes one when none comes | inbox slot `(agent, session, context)`, one kernel instance per (agent, context), working memory key `context_id or session_id`, mailbox slot |
| **trace id** | one request | `child_traceparent` (random), or in `mas-ctl` a hash of (session, agent, user turn) so a replay repeats it | `traceparent` header, `_begin_request` (turn counts and `max_turns`/`max_s` per (agent, session, trace)), `TurnLog.trace`, turn ids |
| **message id** (`Envelope.id`) | one message, and the turn it brings | the link (`uuid4`), or the caller (an A2A `messageId`) | de-duplication in the inbox; it is the **turn id** of a turn a message started (`LoopTask.turn_id`, the controller's `turn_id`) |
| **end id** (`TurnLog.tid`) | the termination of one turn: `turn-end:<trace>:<agent>:<n>` | the inbox, per turn | message id of the send that ends the turn, so a replay is dropped; `turn_end*` events |
| **A2A task id** | one A2A unit of work | the A2A library, never MAS | executor bookkeeping, a verifier's `meta["task_id"]`, a transport correlation key |
| **A2A message id** | one A2A message | the A2A client library, or fixed by a layer above | the message id of its envelope |
| **correlation id** (int) | one operation of one kernel (a model call, a tool call): its number | `RunLedger.allocate_correlation_id`, per kernel; the infra pipelines and the delegation bus reuse the number of the operation they handle | pairs start and end of an op; sent to a peer, who keeps it as `upstream_correlation_id` |
| **call id / caller call id** | one observability interval (a call) | the observability operator (`uuid4`) | obs records; sent with a delegation as `caller_call_id` |
| **provider tool call id** | one tool call as the model API names it | the model provider | binds a tool result to its call in the model messages |
| **conversation id** | a context id made unforgeable by the caller's identity: `own.<owner>.<digest>` | `conversation_id(caller_owner(caller), client_id)`, once, where a request enters (the A2A listener, an identity layer) | the context id behind it |
| **run id** | one lab or benchmark run, in the forms its places need (`UI_RUN_ID`, `scenario__itemN__rN`, a 20-hex content hash, the run folder) | the lab | results, run cache, telemetry `run_id` |

Short forms in the next sections: RT = `runtime/src/mas/runtime`, LS = `library-standard/src/mas/library/standard`,
IOA = `library-ioa/src/library_ioa`, CTL = `ctl/src/mas/ctl`.

## Context id: the activation token

Code: `LS/lib/comm/context.py`, `LS/lib/comm/receive_host.py`, `CTL/executor/contexts.py`.

- **Created.** `outgoing_context(explicit, sender, recipient, intent)`: an explicit id stays; else a delegation
  (intent `""` or `task`) mints `mint_context(parent, session, sender, recipient)`; else the sender's current context.
  The mint is deterministic: the same agent delegating to the same peer from the same context and session gets the
  same id, so the peer carries on one conversation (and keeps its memory). The four names are hashed as a JSON list
  (128 bits), so no choice of names makes two quadruples one id.
- **Resolved.** The inbox slot is `(agent, session, context)`. `ContextPool.instance(agent, context, base)` gives one
  agent instance per (agent, context). The working memory key is `context_id or session_id`.
- **State.** The activation state of the slot (`idle`, `active`, `waiting`; see the design note), the inbox queue,
  the instance and its memory.
- **Carried.** `put(..., context_id=)`, `asend(context_id=)`, the contextvar `mas_envelope_context`, `Envelope.meta`
  in a stack, the A2A `contextId`, the `"context_id"` field of SLIM and LocalGroup messages.
- **Lifetime.** The run. The same (parent, session, sender, recipient) always lands in the same slot.
- **Isolation.** A property of the MAS, not of one transport. Two delegations that differ in session, parent context,
  sender or recipient never reach one context of a peer, and the same four always do. A context the caller names
  reaches the peer as it was written. The agent_comm kit asks every link: `AC-19` (the same session asking again
  carries on), `AC-20` (sessions, parent contexts, senders and recipients never meet in one context) and `AC-21`
  (a named context arrives unchanged), over the local, group, stack and A2A meshes. A link that breaks one is caught by
  a mutant in the kit's own tests, and the minting is checked over every quadruple of a name grid and at random
  (`library-standard/tests/test_context_ids.py`). A hosted conversation runs in the context of its session id.

## Session id

- **Created.** At the entry point of a run (`SessionController`, `mas_session.prepare`, `SessionManager.create/resume/fork`,
  each benchmark run, one per A2A listener). A message that names none is served in the session of the host that
  received it.
- **Used.** Inbox key, queues and locks, checkpoints (a fork gets a new id and a `parent_session_id`), steer and
  preempt registries, `Envelope.session`, obs `session_id`.
- **Carried.** In process: `Envelope.session` and the contextvar `mas_envelope_session`. SLIM and LocalGroup send it
  as `"session"`. A2A sends carry it as `mas.session` metadata; the receiver keeps its own session and the sender's is
  for joining records. A SLIM *session* is a transport channel of the SLIM library and is not a MAS session.

## Trace id and the request

- **Created.** `child_traceparent` in `LS/lib/stack/trace.py` (the stack stamps every send), or by
  `ReceiveHost.run_request`. In `mas-ctl` a user turn uses a hash of (session, agent, user turn id), so replaying the
  same user turn gives the same trace and sends nothing twice.
- **Used.** `_begin_request` counts the turns of a request at each agent (the bound `max_turns`, `max_s`), the turn id
  is built from it, and `ReceiveHost.ingress[trace]` remembers which user endpoint to answer.
- **Carried.** The `traceparent` header (with `tracestate` and `baggage`, the only hop-safe headers), the contextvar
  `mas_comm_headers`, A2A message metadata, SLIM `"headers"`.

## Turn id and the end of a turn

A turn started by a message has the id of that message (`Envelope.id`: the A2A `messageId`, or the one the link made),
so a resend names the same turn. A turn a user started has the controller's `u<n>`.

`turn_message_id(trace, agent, n)` = `turn-end:<trace>:<agent>:<n>` is the **end id**. It is the id of the one message that ends the
turn (a `reply`, an answer, a send with the end flag, or the `turn_end` call). A turn replayed after a checkpoint
restore makes the same id and the receiver drops the repeat. The turn number is per (agent, session). See
`docs/design/turn-end-tokens.md`.

## A2A ids

- **`contextId`.** It is the MAS context id everywhere: in the stack, in the listener, in `LoopTask.context_id`, in
  `A2AHarnessLoop`. The caller's, or made by the listener when none (`uuid4`). For an authenticated caller it is put behind
  the caller once, by `conversation_id(caller_owner(caller), contextId)` where the request enters, so two callers cannot
  share a conversation by choosing the same id; a verifier's owner key is used as it is, a name a transport
  authenticated is turned into an owner key. An id that looks like such an id is refused from a caller with no name.
- **Task id.** Made by the A2A library; a first message names none. MAS keeps it only as `meta["task_id"]` for a
  verifier and in the transport correlation key `context|task|message`. It is not a context or a token.
- **Message id.** The message id of the envelope: it de-duplicates a repeated message and is the turn id.

## The inbox

Every request reaches an agent through its inbox (`ReceiveHost`), whatever brought it: a peer over SLIM, LocalGroup or in
process, an A2A request over the stack, the A2A listener of `mas-ctl serve`, `chat`, `tui` and `run-mas`, or a user input
(`run_request`). A transport reaches it by the agent-comm contract (`put` / `aput`); an agent loop a spec names is put behind it by `LoopInbox`, for the listener and for a benchmark run alike.

- **One host per agent.** It owns the queue, the dedup table and the activation slots of that agent.
- **A queue per (agent, session).** Messages wait in it in order; the receive API plugin decides to start, queue, steer,
  forward, drop or decline each one.
- **A slot per (agent, session, context).** It is `idle`, `active` or `waiting`; one turn at a time runs in it.
- **The A2A listener.** One session for the life of the listener; each A2A conversation is a context of it (the
  `contextId` behind its caller), with its own agent instance. A message goes through `put`, so a resend of one message
  id is the first one's result, and the listener has the same slot and queue rules as any other transport.

## Request trace on records

The trace id of the request is on every native observability record of a turn (`trace_id`), on the spans the telemetry
converter makes from them (`mas.trace_id`), on the inbox turn events, and on the A2A transport events and wire. One id
joins them.

## Correlation, call and tool-call ids

A kernel numbers its operations with an integer `correlation_id`. The observability operator gives each operation
interval a `call_id` (`uuid4`); the driver puts that id on the dispatched call, and it travels to a delegate as
`caller_call_id` and `mas.caller_call_id`. The model provider's own tool call id is kept apart (`call_slots`) and is
what the model messages use. Peers receive the caller's `correlation_id` as `upstream_correlation_id`; it is not their
own counter.

## Where each id travels

| Transport | session | context id | trace | message id | correlation, caller call |
|---|---|---|---|---|---|
| in process (inbox) | `Envelope.session`, contextvar | `put(context_id=)`, contextvar | `traceparent` header | `Envelope.id` | keyword arguments |
| A2A | `mas.session` metadata | `contextId` | HTTP header or message metadata | `message_id` | `mas.correlation_id`, `mas.caller_call_id` metadata |
| SLIM | `"session"` | `"context_id"` | `"headers"` | `"id"` | JSON fields |
| LocalGroup | `"session"` | `"context_id"` | `"headers"` | `"id"` | JSON fields |
| MCP | not carried | not carried | not carried | n/a | the MCP session id belongs to the MCP SDK and never joins MAS ids |

## Hop, activation and trace on events

- A turn event of the inbox (`turn_end`, `turn_end.skipped`, `turn_end.after_end`) carries `trace`, `context` and `hop`.
  `hop` is the transport's id for the work when it gave one (the A2A task id, bound from the inbound envelope), else the
  turn id.
- An A2A transport event of a delegation carries the task id as `hop` and an `activation`: the task state `working`
  stands for `waiting`, `completed` for `active`, `input-required` and `auth-required` for `hold`, and `failed`,
  `rejected` and `canceled` for `failed`. It is recorded only; nothing decides on it.
- An A2A message carries the request's `traceparent` in its observe metadata, and the receiving side records it.
