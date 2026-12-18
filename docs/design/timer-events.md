<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Timers are events

An agent only runs when something arrives: the user's task, or a message from a peer. A design pattern that waits
for peers (a vote, a negotiation with a deadline) has a problem when a peer stays silent: nothing arrives, the agent
never runs again, and the run ends `ok` with no outcome.

A timer fixes that. It is an event source: at a due time it puts a message in the agent's inbox. It is not a service,
and the runtime has no timer code. It is the `timer` system plugin.

## A tiny example

A vote opener sends a ballot to `b` and `c`, and wants both answers within 30 s.

- It calls `timer_set(id="deadline-b", after_s=30)` and `timer_set(id="deadline-c", after_s=30)`.
- `b` answers: the opener calls `timer_cancel("deadline-b")`.
- 30 s pass and `c` is silent: the opener gets a message from itself whose text is `deadline-c`. It gives up on `c`
  and tells the user. A pattern that has nothing to do with a timer reads it like any message and ignores it.

An agent that lists `timer` in `spec.system_plugins` gives the same two tools to its model:

```yaml
spec:
  system_plugins:
    - timer: {max_timers: 5, max_after_s: 3600}   # both optional, no limit by default
```

A model that calls `timer_set(id="check the build", after_s=600)` gets a message "check the build" ten minutes later.

## The rules

- **A timer is a message.** When due, the inbox puts a message from the agent to itself (`intent: inform`, text = the
  timer's id). The link sets the sender, so a user or a peer cannot send one. It obeys every inbox rule: one turn at a
  time, arrival order, `when_busy`. A `hybrid` filter never holds back a message from the agent itself.
- **On the activation machine** the message is the ordinary `start` event: an idle slot begins a turn, an active or
  waiting slot queues it behind the running turn. The table has no timer row.
- **Several timers per agent and session**, each named by its id. Arming an id already armed replaces it.
  `timer_cancel` drops one.
- **The kernel reads no clock.** The plugin and the inbox keep the due times. They are wall-clock times in the inbox
  checkpoint; a run loaded in another process arms them again, and a time already past fires at once.
- **A pending timer keeps the inbox busy.** The run waits for it as for a message, within its drain time; past that
  time the run fails with `inbox did not drain`, never with a silent `ok`.
- **Only an agent whose receive API starts a turn on a queued message** (`inbox`, `hybrid`) can receive a timer; the
  tool says so to the caller otherwise.
- **A pattern that arms timers says so on its card**: `needs: {system_plugin: [timer], receive_api: [inbox, hybrid]}`.
  `mas-ctl validate` and the run load refuse an agent that lacks either, and chat, tui and serve refuse the agent (they
  give it no inbox).

## What stays outside

- `turn_end` bounds (`max_turns`, `max_s`): rules about a request, checked when a turn is decided.
- Model, tool and transport timeouts: a deadline inside one call.
- A deadline that forces a *waiting* slot to end: a pattern can already do it when its timer message arrives.

## The machine as a table

The timers of an inbox are a machine too, run from its spec and checked against the real host (`machine_conformance`).
Two ids stand for any number; each behaves as the other.

<!-- machine-table: timer_inbox -->
The table of `timer_inbox`, written from `mas/runtime/machines/specs/timer_inbox.yaml` (do not edit it here: change the spec and run `python -m mas.testkit.machines.docs --write`).

| Input | When | Next state | Output | Answers |
|---|---|---|---|---|
| `arm_a` | `a == 'off'` | `a` = `'armed'` | `'armed'` | `timer-events#several-timers-per-agent-and-session` |
| `arm_a` | `a == 'armed'` | unchanged | `'replaced'` | `timer-events#several-timers-per-agent-and-session` |
| `cancel_a` | `a == 'armed'` | `a` = `'off'` | `'cancelled'` | `timer-events#several-timers-per-agent-and-session` |
| `cancel_a` | `a == 'off'` | unchanged | `'unknown'` | `timer-events#several-timers-per-agent-and-session` |
| `fire_a` | `a == 'armed'` | `a` = `'off'` | `'message'` | `timer-events#a-timer-is-a-message` |
| `fire_a` | `a == 'off'` | unchanged | `'ignored'` | `timer-events#a-timer-is-a-message` |
| `stale_a` | always | unchanged | `'ignored'` | `timer-events#a-timer-is-a-message` |
| `arm_b` | `b == 'off'` | `b` = `'armed'` | `'armed'` | `timer-events#several-timers-per-agent-and-session` |
| `arm_b` | `b == 'armed'` | unchanged | `'replaced'` | `timer-events#several-timers-per-agent-and-session` |
| `cancel_b` | `b == 'armed'` | `b` = `'off'` | `'cancelled'` | `timer-events#several-timers-per-agent-and-session` |
| `cancel_b` | `b == 'off'` | unchanged | `'unknown'` | `timer-events#several-timers-per-agent-and-session` |
| `fire_b` | `b == 'armed'` | `b` = `'off'` | `'message'` | `timer-events#a-timer-is-a-message` |
| `fire_b` | `b == 'off'` | unchanged | `'ignored'` | `timer-events#a-timer-is-a-message` |
| `stale_b` | always | unchanged | `'ignored'` | `timer-events#a-timer-is-a-message` |
<!-- /machine-table -->

## Determinism

A due time is wall-clock time, so a peer's answer near the deadline can win in one run and lose in another. A lab that
wants one path gives the peers and the deadline enough room. A timer message's text is its id, so a model call it leads
to has the same request, and the same cache key, whatever time it fired.
