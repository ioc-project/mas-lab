<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Timers: wake-ups

An agent only runs when something arrives: the user's task, or a message from a peer. A design pattern that waits for
peers (a vote, a negotiation with a deadline) has a problem when a peer stays silent. Nothing arrives, so the agent
never runs again, its deadline never passes for it, the inboxes go quiet and the run ends `ok` with no outcome.

A wake-up fixes that. At the end of a turn, the pattern asks for another turn of its own agent later. This is the one
timer MAS Lab has.

## A tiny example

The opener of a vote gets the user's task, sends the ballot to its peers, and ends its turn with:

```python
EmitClientResponse(content="vote in progress", wake_after_s=30)
```

- A ballot arrives after 10 s: the agent runs a turn for it. That turn ends with `wake_after_s=20`, as 20 s are
  left before the deadline.
- No ballot arrives: 30 s later the agent gets a turn whose text is `[wake-up]` (`WAKE_UP_TEXT`) and whose sender is
  the agent itself. The pattern sees its deadline has passed, gives up, and tells the user.

The pattern's card says it needs an inbox, so a run that cannot give it one is refused before it starts:

```yaml
- type: design_pattern
  name: vote
  module: my_library.vote
  class: Vote
  needs:
    receive_api: [inbox, hybrid]
```

## The rules

- A turn asks with `EmitClientResponse.wake_after_s` (seconds from now). The kernel reads no clock: the pattern works
  out the delay from its own state and its own clock.
- Each turn end says it again. A turn that does not ask cancels the wake-up asked before; a new one replaces it.
- One wake-up per agent and session. A pattern that needs several timers keeps them in its own state (see below).
- The wake-up is a message from the agent to itself, put in its own inbox when it is due. So it obeys every inbox rule:
  one turn at a time, a message that arrives first is served first, and the turn it starts is an ordinary turn. A
  `hybrid` filter (channel, intent, field) never holds a wake-up back.
- A pattern knows a wake-up by its text and its sender: the agent itself. The link, not the caller, sets a message's
  sender, so a user or a peer cannot send one.
- Only an agent whose receive API starts a turn on a queued message (`inbox`, `hybrid`) gets wake-ups. A pattern that
  asks for them says so on its card (`needs: {receive_api: [inbox, hybrid]}`). Then `mas-ctl validate` and the run
  load refuse an agent with another receive API, and chat, tui and serve refuse the agent: they give it no inbox. The
  error names the agent, the pattern and the receive API it needs. A pattern that asks without saying so on its card
  gets a warning in the log and no wake-up.
- A pending wake-up keeps the inbox busy. The run waits for it as for a message, within the run's drain time; past
  that time the run fails with `inbox did not drain`, never with a silent `ok`.
- The due time is kept as a wall-clock time in the inbox's checkpoint (`wakes`). A run loaded in another process
  arms it again for the same time; a time already past fires at once. The inbox takes its clock as a parameter, so a
  test can set the time.

## Several timers: one per message owed

A protocol that owes an answer per message (for example one deadline per proposal it sent) needs many timers. The
pattern keeps them as data, and the one wake-up is the next of them:

- Send a proposal: add `owed[id] = now + 30` to the pattern's state.
- End every turn with `wake_after_s = min(owed.values()) - now`, or none when nothing is owed.
- A reply arrives: delete `owed[id]` (that is the cancel); the turn end asks for the next deadline.
- A wake-up arrives: handle every entry whose time has passed (that is the tick).

The pattern's state is in the checkpoint, so the timers are too. The kernel and the inbox never know how many there are.

## Where it is honoured

`ChainHandles.waker(agent)` gives the session controller of each agent of the run a way to ask its own inbox:
`run-mas`, the lab runner, and every agent turn the run starts. Chat, tui, serve and an agent run alone have no inbox:
a pattern whose card needs one is refused there, any other pattern's request is ignored.

## Determinism and replay

- The time a wake-up fires is wall-clock time. If a peer answers near the deadline, two runs can take different paths:
  in one the answer comes first, in the other the wake-up. That is what a deadline means; a lab that wants the same
  path every time gives the peers and the deadline enough room.
- The wake-up turn's text is always `[wake-up]`. A model call it leads to has the same request, so it has the same
  cache key, whatever time it fired.
- The delay is in the pattern's state and the turn end, not in the manifest: a run's cache key does not change.

## Alternatives, and why not

- **A timer service as a plugin** (a fixture or event source that sends a message at a time). It needs an address for
  every agent, a protocol to set and cancel a timer, and its own state in the checkpoint. The inbox already has
  addresses, ordering and a checkpoint. It would be a second inbox.
- **A deadline guard on a state-machine transition, tried on every clock tick.** Every agent would run on every tick,
  even when nothing is due: turns, events and trace lines for nothing, and a run that is never quiet, so it cannot
  end on its own. The tick rate also changes when a guard fires, so runs differ. A guard is any expression, so the
  kernel cannot know when it becomes true; the pattern can, and turns it into a delay.
- **A scheduler in the session controller.** Each entry point (run-mas, chat, tui, serve, the lab) would need its
  own, and it would race the inbox: a message and a timer could start two turns at once. The inbox already serves
  one turn at a time.
- **Several named timers in the kernel** (`set_timer(name)`, `cancel_timer(name)`). It moves the pattern's bookkeeping
  into the runtime. One wake-up plus the pattern's own list does the same with one field.

So the runtime keeps one optional field on the turn end. The inbox, which is a library plugin, does the rest.

## Not done

- No library pattern asks for wake-ups yet; `state_machine` signals with `elapsed` could, by asking for their soonest
  deadline.
- A pattern cannot yet ask for a model call that offers no tools (a final answer call). That is a change of its own.
