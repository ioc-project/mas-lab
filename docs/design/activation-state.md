# Who is active: one small state machine

Status: built. The slot state, the loop stop for every pattern, the hop (the A2A task id when the transport gives one, else the turn id) on turn events, the A2A task-state mapping on transport events, the trace id on the A2A wire, the optional `max_delegations` and `max_depth`, and `docs/references/ids.md`. Every ingress goes through the agent inbox, the A2A `contextId` is the context id everywhere (put behind its caller once), the request trace id is on native records, telemetry spans and A2A events, a turn started by a message has that message's id, and the loop task and infra chain use one name per id (`LoopTask.context_id`/`turn_id`, `InfraChainContext.correlation_id` as the operation number).
(`library-standard`), **[ctl]** (`mas-ctl`), **[a2a]** (`library-ioa`).
It builds on `turn-end-tokens.md` (how a turn ends).

## Tiny examples

1. `a` gets the user's question and calls `send(to: b, end: true)`. `a` is now **idle**: its inbox still takes
   messages, but its logic and its model loop do not run. `b` goes idle -> **active**. `a` made no more model call.
2. `a` delegates to `b` (`task`). `a` is **waiting** (it wants the answer back), `b` is active. When `b` answers, `a`
   is active again. `b` answered, so `b` is idle.
3. `a` is idle. `c` sends it a message. The message waits in the queue. It runs when `a` is made active again.

The end flag and a delegation's answer are the same thing: **passing the activation token**.

## The rule

An agent runs only while it is active, and only for the token it holds. A send with the end flag is the strict
equivalent of the agent offering no further tool and letting the default `turn_end` run: the turn is over, no more
model call, no more tool call. There is no `after_end: continue` setting: this is the rule, not an option.

## States and events

State per agent and per context id (see "Tokens"); the request (trace id) is an attribute of the active state.

States: **idle**, **active**, **waiting**.

| state \ event | message received | send with end flag | delegation sent | delegation answered | turn failed | wake-up (queue not empty) | bound reached |
|---|---|---|---|---|---|---|---|
| idle | queue it | refuse (not active) | allowed -> waiting (the slot then has no running turn: `delegate` is allowed in every state) | refuse (no answer is awaited; a duplicate answer changes nothing) | n/a | start turn -> active | n/a |
| active | queue it (`when_busy` decides, as today) | -> idle; recipient is activated; end the loop | -> waiting | n/a | -> idle; error call runs | n/a | -> idle; error call runs, no turn starts |
| waiting | queue it; a call is declined (`when_waiting`, as today) | refuse (a delegated turn cannot end by a send) | allowed (fan-out), refused only when the optional `max_delegations` limit is reached | all open answers back -> active (or idle when no turn runs); else stay waiting; an answer when none is open is refused | -> idle; error call runs | n/a | n/a (delegations are bounded by the caller's turn) |

The table is the spec of the activation machine (see "The machine as a Mealy machine" below); where the two differ, the
spec is right. A refused event changes nothing. Outputs (the Mealy side): start turn, queue message, end loop, refuse with a reason, run the `turn_end` call.
"Refuse" always returns the existing `[send] ...` text, so models read the same errors.
A turn that stops for a human (HITL) is **active** with its loop parked: no new state.
A turn starts (`begin`) whenever none runs, also in a `waiting` slot that has no running turn: the message that reaches it
is run, and the host, which counted a turn, can only free the slot when that turn ends.

A delegated turn (started by a `task` or `ask`) is active like any other; its end is the answer to its caller, so a
send with the end flag in it is refused (as today, `check_end`).

## What a non-active agent may do (PROPOSAL: user to decide)

An idle or waiting agent may:

- take messages into its queue (always);
- if it is a moderator-style relay: forward a message **unchanged** (`forward` decision of the receive API).
  It must not add content. A relay that changes the text needs a turn, so it must be active.

Nothing else: no tool call, no model call, no send of its own.

## Where "who is active" lives today (to unify)

| What | Where | Role |
|---|---|---|
| busy count | `ReceiveHost._inflight` + `_enter/_leave` [lib] `lib/comm/receive_host.py` | "a turn runs here" per (agent, session, context). Feeds `AgentView.status` |
| delegation wait | `ReceiveHost._waiting` + `waiting_on_call`, `sender_waits` [lib] (`receive_host.py`, used by `agentcomm/local.py`, `stack.py`) | "this agent waits for a call": feeds `AgentView.waiting` |
| turn log | `TurnLog`, `_TURN`, `check_end`, `note_end`, `turn_ended`, `current_turn_id` [lib] `lib/comm/turn_end.py` | one termination per turn, `delegated` flag, replay of sends after a restore |
| open turns | `ReceiveHost._open`, `_routed`, `_settled`, `_paused`, `_turn_no`, `_requests` [lib] | per turn / per request bookkeeping (these are checkpoint data: they stay) |
| end check on put | `ReceiveHost.put` calls `check_end` (line ~474) [lib] | drop the repeat of a termination |
| end check on send | `system_tools/send.py` (`check_end`, `note_end`, `current_turn_id`) [lib] | refuse a second termination, record the first |
| loop stop | `design_patterns/react.py:106` (`turn_ended`) [lib] | only `react` stops its loop at the end send. `plan_execute`, `supervised`, `moderated_rounds`, `orchestrated_rounds` etc. do not: they go on to the next tool call and are refused there |
| worker idle test | `ReceiveHost._serve_one` (`(*key, "") in self._inflight`) [lib] | the worker reads the busy count |
| quiet test | `quiet`, `stats`, `_async_agents` [lib] | read `_inflight` |
| run entry | `ReceiveHost.run_request` `_enter` [lib]; `ctl/session/controller.py:165` [ctl] | a user turn marks the agent busy |
| receive API view | `runtime/contracts/receive_api.py` `AgentView(status, turn_count, waiting)` [runtime] | what plugins see: this is already the machine's output, as two flags |

## Design

One small class in `lib/comm/activation.py` [lib], about 60 lines, owned by the `ReceiveHost`. It replaces
`_inflight`, `_waiting` and the state half of `TurnLog`:

```
class Activation:                       # one per (agent, session, context)
    state: "idle" | "active" | "waiting"
    trace: str                          # the request that holds the token
    open: int                           # delegations sent and not answered
    ended: bool                         # this turn passed its token (end flag)
    def on(event) -> action             # the table above, as a dict {(state, event): (next, action)}
```

- The table is a literal dict, so it can be read, and tested row by row (below).
- `ReceiveHost._put` asks `activation.on("message")` instead of reading `_inflight` / `_waiting`; `AgentView` is
  built from the same record (`status` = state != idle, `waiting` = state == waiting). The plugin contract does not change.
- `send` asks `activation.on("end")`: it replaces `check_end` / `note_end` / `turn_ended`. A refusal gives the same
  texts as today.
- **The loop stop is made once, not per pattern.** `RuntimeKernel._evaluate_loop` [runtime] is the one place every
  pattern's evaluation goes through. If the turn is idle (it passed its token), it answers `PASSED` and the loop ends.
  The receive loop binds the fact with `bound_turn_passed` (`runtime/contracts/turn_end.py`). The `react` check is gone.
- The turn's id (trace + agent + turn number), the bounds (`max_turns`, `max_s`), the error call and the checkpoint
  data (`_routed`, `_settled`, `_requests`, `_turn_no`, the inbox checkpoint) do not change. Existing specs,
  tutorials, `turn_end` params, the `x-mas-end` header and the `mode` marker/pass keep working.

### What is deleted

- `ReceiveHost._inflight`, `_enter`, `_leave`, `_waiting`, `waiting_on_call` (one record replaces them).
- `turn_end.py`: `check_end`, `note_end`, `turn_ended`, and the `sent` / `delegated` / `replay` fields' logic that the
  record now holds. `current_turn_id` and `turn_message_id` stay (ids).
- the `turn_ended` check in `react.py` (the dispatcher does it for every pattern).
- `TurnLog` shrinks to the turn's identity (agent, session, number, tid, trace, replay), or goes if the record holds them.

## Tokens: how they are created today, and the rules we propose

### From the code

- **A token is a request** (trace id). A user input makes a new trace (`run_request`, `receive_host.py`). A message
  carries the trace in `traceparent`; `_begin_request` counts turns per (agent, session, trace).
- **A turn has one termination** (`turn_end.py`): reply, a delegation's answer, or a send with the end flag.
- **A delegation is inside the caller's turn**: it cannot end by a send (`check_end`), and the bound does not cut it:
  `_run_counted` computes `stop` only when `not delegated`. It is bounded by its caller's turn.
- **context_id** is the *activation slot* inside an agent (`lib/comm/context.py`: "the activation token of a turn").
  `outgoing_context` mints one for a delegation: `ctx-` + sha256(parent context, sender, recipient)[:12], so the
  same agent delegating to the same peer from the same context re-uses it (one conversation). `ask`, `inform`,
  `publish` keep the sender's context. The inbox runs one turn at a time per (agent, session, context) (`_put`,
  `slot`); `mas_session.py:882` makes one agent instance per context.
- **A2A**: `context_id` is the A2A `contextId`. On an incoming message it is the caller's, or, if the caller sent none,
  a fresh uuid (`library-ioa/.../a2a/layer.py:386`, `exposure.py:228`). Behind a verifying layer it is hashed with the
  verified owner (`conversation_id`). `task_id` is made by the A2A server library, never by MAS: MAS only uses it as
  a fallback turn id (`exposure.py`, `turn_id=message_id or task_id`). So: **context_id = who/what conversation
  (MAS-owned slot), task_id = one A2A unit of work in it (library-owned, transport detail)**. One context can have
  many tasks; a task is not a token.
- **Limits today**: none on delegation depth or fan-out. Fan-out to several agents at once is allowed and uncapped
  (`turn-end-tokens.md`, "Several tokens"). `MAX_DELEGATION_DEPTH = 4` in `lib/identity/contract.py` limits the
  *identity grant chain* only, not the work. The only structural limits are the inbox `limit` per agent (64) and
  `FORWARD_LIMIT` for forward hops. Because the context id hashes the parent context, a delegation cycle
  `a -> b -> a -> ...` mints a new context at each hop, so it never meets the "waiting" refusal and nothing cuts it
  except the model stopping.

### Proposed rules (decisions flagged for the user)

1. **Token = (request trace id). Slot = (agent, session, context id).** The machine is keyed by the slot; the trace
   is an attribute. *(Safe: it is how the code already works.)*
2. **A delegation opens a new context, hence a new slot, not a new token.** The request (trace id) is the same; it is
   a child activation of the caller's. It is what the code does now. *(No change.)*
3. **One end per slot, one answer per delegation.** *(Already true; enforced by the table.)*
4. **A delegation returns to the slot it left.** The answer goes to the caller's slot (the caller moves waiting ->
   active when its last open delegation is answered). *(Same as now, made explicit by `open` count.)*
5. **DECISION 1 (flag): bound the depth of a delegation chain, no limit by default.** A `max_depth` on `turn_end`
   (like `max_turns`), counted as the length of the chain of open delegations of a request. Today a delegation
   cycle is unbounded. Proposal: *not implemented now* (it is a new setting, and the repo rule is no limits by
   default); the machine keeps `open` so adding it later is one line. Without it, a cycle of delegations is only
   stopped by the model.
6. **DECISION 2 (flag): fan-out stays uncapped.** Same reasoning; the receiving inbox `limit` is the only cap.
7. **DECISION 3 (flag): a delegation never opens a new request token.** Only a user input (or, later, a timer or an
   event) creates a trace. The context id is a slot name, not a token.
8. **A2A**: a task id is not a token and the machine never reads it. A fresh context id made by the A2A layer for a
   message that names none is a new slot, same trace as the message's `traceparent`.

## Ids: context id, task id, trace id (proposal from the user, checked against the code)

Proposal: reuse the received `context_id` (create one only at the first user message); never replace it by the A2A
`task_id`; keep a mapping request (trace id) <-> context id <-> per-hop task id. Draft rules: (1) a token pass keeps
the context id, the receiver gets a new task, we record it; (2) a delegation keeps the context id and has its own
task whose state maps to the activation state (working = waiting, completed = active again, input-required = human
hold, failed = failed delegation); (3) a new context id only for a really separate conversation, limited explicitly.

### What is true today

| Question | Today | File |
|---|---|---|
| Does a token pass keep the context id? | **Yes.** The `send` tool's end send has intent `inform` (default when `end` is set), and every intent but `task` keeps the sender's context | `send_api/builtin.py:181`, `lib/comm/context.py` (`outgoing_context`) |
| Does a delegation keep it? | **No.** A `task` (and an empty intent) mints a derived context: `ctx-` + sha256(parent, sender, recipient)[:12]. Not random: the same caller, peer and parent give the same id | `lib/comm/context.py:30`, used by `agentcomm/local.py:125`, `stack.py:177` |
| Why it mints | One turn at a time per (agent, session, context), so a delegation that returns to its starter would meet the caller's own waiting slot (declined as "busy waiting"), and the delegate gets its **own instance and memory per context** | `receive_host.py` `_put` (`slot`), `ctl/executor/mas_session.py:882-885` |
| Where a fresh uuid is made | The A2A listener, when a message names no context (the handler never sees an id it was not sent); the session id at the entry of a run (`SessionController`, `mas_session`, one per A2A listener). A user turn runs in the empty context `""` | `exposure.py`, `controller.py`, `mas_session.py` |
| Is `task_id` kept? | **Barely.** Inbound A2A: `layer.py:411` puts it in the envelope `meta` (for the verifier), `hooks.py:36` uses it in a correlation key, `exposure.py:251` uses it as a fallback turn id. The A2A client sends none: the SDK makes the task. It is never stored against the trace or the context, and never read by the inbox or the activation state | as listed |
| Mapping trace <-> context <-> task | The trace id is on every native record (`trace_id`), on telemetry spans (`mas.trace_id`) and on A2A events; a turn event carries trace, context and hop (the A2A task id, else the turn id) | `ids.md` |

### Against the draft rules

1. Token pass = same context id: **already true.** Only the "record the receiver's task" part is new.
2. Delegation = same context id: **not true today, and not safe to change.** The minted context is what gives a
   delegate its own memory and lets a cycle or a fan-out of the same peer run side by side. Reusing the caller's
   context would (a) make a delegation that comes back to its starter hit the waiting slot, and (b) merge the
   delegate's memory with the caller's. The task-state mapping (working/completed/input-required/failed ->
   waiting/active/human hold/failed) is compatible and cheap, and maps to the table above: it only needs the task id
   to be recorded.
3. New context only for a separate conversation, limited explicitly: **today every delegation is one.** To follow
   rule 3 literally, a delegation would keep the context by default and a peer would opt in to a separate memory.

### Proposal for this work (backwards compatible)

- Keep `outgoing_context` as it is. Its id stays the slot name of the activation machine, per the Tokens section.
- Add the mapping as one small record per hop in the activation state: `{trace, context, task}`. `task` is filled
  where the transport has one (A2A inbound `meta["task_id"]`, the answer's task for an outgoing A2A call) and is
  empty on the local transport. It is for tracing and for the task-state mapping; the machine does not read it to decide.
- Never use `task_id` as a context or a token.

### Decisions for the user

- **D4:** keep the minted context for a delegation (recommended, compatible), or make a delegation keep the caller's
  context and make a separate memory an opt-in (breaking: memories and cycle handling change).
- **D5:** record the task id in the activation state now (recommended, small), or later with the A2A work.
- **D6:** map A2A task states to activation states now, or only describe it here. It needs the A2A client to read
  the task state of an outgoing call; today it returns the final text only.

## Decisions taken so far (user)

- **Depth bound and fan-out:** built as optional `turn_end` params, none by default: `max_depth` (delegations that lead to a turn; counted where the turns run in one process, it restarts at 0 across a process or transport) and `max_delegations` (answers one turn leaves open; `0` forbids delegating).
- **Fan-out:** uncapped by default; `max_delegations` caps it when set.
- **Delegating again:** a delegate may delegate in turn (allowed); `max_delegations: 0` on an agent prevents it. Only user input creates a trace; a delegation is a new slot inside the same request.
- **Relay rule (built as it already worked):** a `forward` receive API passes the message on unchanged, from an agent that holds no slot and so is never active. A test locks it. The state depends on the context id, always. A relay
  (a pattern that only passes messages on) works in a context of its own, or is not tied to a
  context at all: then it has no token to get, or the token is implicit. The machine must say, per context, whether
  the relay is active; the "forward unchanged" rule above stays a proposal until a case is read.
- **Timing:** code only after the restack; the note stays uncommitted until then.

## Offline verification (later, not built now)

The table is a literal dict of (state, event) -> (state, action). Cheap checks to add later:

- an exhaustive test: every state x event has a row (no hole), and the end flag from `idle` or `waiting` is always a refusal;
- a reachability check on the same dict (idle is reachable from every state; no state without exit);
- if the topology and the table must be proved together (no deadlock of two agents waiting on each other), model the
  slots as places and the sends as transitions in a Petri net and check it with a tool such as `pnml`/`tina`. Not now.

## Plan

1. (done) This note.
2. `lib/comm/activation.py`: the table and `Activation`; unit test of every table row (fails before: module absent).
3. `ReceiveHost`: replace `_inflight`/`_enter`/`_leave`/`_waiting`/`waiting_on_call` by the record; build `AgentView`
   from it; `_serve_one`, `quiet`, `stats` read it. Keep the plugin contract.
4. Send path: `check_end`/`note_end`/`turn_ended` become `activation.on("end")`; keep refusal texts.
5. Loop stop in the shared dispatch for every pattern; delete the `react.py` check.
6. Tests that fail before and pass after: (a) `plan_execute` (or any non-react pattern) makes no model call after an end
   send; (b) an end send in a parallel tool batch skips the remaining calls; (c) the table is complete; (d) a message to
   an idle agent is queued and runs on wake-up; (e) existing checkpoints of the inbox still load.
7. Run `library-standard`, `ctl`, `runtime` suites, the root `tests/` guards, `ruff` on the changed files; CHANGELOG line;
   one squashed signed commit.

## The machine as a Mealy machine

The machine is a spec, `mas/runtime/machines/specs/activation.yaml`, run as it is written by the engine of
`mas.runtime.machines.spec`; `activation.step(slot, event, limit) -> (slot, output)` (`lib/comm/activation.py`) is a pure,
total call of it. The slot is `(turns, open)`, two whole numbers with no upper bound; the state (`idle`, `active`,
`waiting`) is read from it. The outputs tell the host what to do. The table is written from the spec:

<!-- machine-table: activation -->
The table of `activation`, written from `mas/runtime/machines/specs/activation.yaml` (do not edit it here: change the spec and run `python -m mas.testkit.machines.docs --write`).

| Input | When | Next state | Output | Answers |
|---|---|---|---|---|
| `start` | always | `turns` = `turns + 1` | `'begin' if turns == 0 else 'count'` | `activation-state#start`, `kernel-invariants#46` |
| `finish` | `turns > 0` | `turns` = `turns - 1` | `'drain' if turns == 1 and open == 0 else 'count'` | `activation-state#finish` |
| `finish` | `turns == 0` | unchanged (refused) | `'refuse'` | `activation-state#finish` |
| `delegate` | `open < limit` | `open` = `open + 1` | `'wait'` | `activation-state#delegate` |
| `delegate` | `open >= limit` | unchanged (refused) | `'refuse'` | `activation-state#delegate` |
| `answer` | `open > 0` | `open` = `open - 1` | `'resume' if open == 1 else 'wait'` | `activation-state#answer` |
| `answer` | `open == 0` | unchanged (refused) | `'refuse'` | `activation-state#answer` |
<!-- /machine-table -->

A refusal changes nothing. The tests check totality, the outputs, and (over random event sequences) the invariants:
counters never negative, answers never exceed delegations, idle exactly when nothing runs or waits. Writing them as a
function found one defect of the earlier version: `finish` was allowed in `waiting` with no turn running, which left
`turns` at -1; it is now refused.
