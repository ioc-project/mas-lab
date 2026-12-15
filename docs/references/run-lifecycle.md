<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Run lifecycle: pause, resume, abort

A run can be paused, resumed, and aborted. This page states what each of them does to the three places where work waits or is counted: the kernel (the agent's turn), the agent slot (who is active in an agent, session and context) and the inbox (the messages queued for an agent). The scheduler of LLM calls (`llm_scheduler`) is covered at the end.

Only the lifecycle events move a paused or aborted kernel. The inbox of an agent follows its kernel: when the kernel takes a pause, a resume or an abort, its inbox is told (`RuntimeInstance.on_lifecycle`; `mas-ctl` registers each agent's inbox in `follow_lifecycle`).

## The rules

| # | Rule | Where it is held |
| --- | --- | --- |
| L1 | **Nothing runs while paused.** The kernel schedules no model call or tool call and applies no input; the inbox starts no turn from its queue and injects nothing into a turn. | `test_no_engine_call_while_paused`, `test_a_paused_kernel_ignores_every_non_lifecycle_event_and_does_not_change` (kernel); `test_nothing_runs_while_paused_and_resume_serves_the_queue_in_order_once`, `test_a_message_injected_into_a_running_turn_is_queued_while_paused` (inbox) |
| L2 | **An input is applied or refused, never lost.** A user input to a paused kernel raises `SessionPaused`; to an aborted one, `SessionAborted`. A message to a paused inbox that nobody waits for (an `inform`, `publish`) is queued where it would have been; a call (`task`, `ask`, or no intent), whose sender waits for the answer, is refused with `HostPaused`. A message to an aborted inbox is refused with `HostAborted`. | `test_an_input_is_applied_or_refused_never_lost`, `test_a_call_is_refused_while_paused_and_leaves_nothing_behind`, `test_abort_refuses_the_queue_tells_the_senders_and_holds_nothing` |
| L3 | **Resume continues exactly.** A pause then a resume changes nothing but the lifecycle state. The held operations whose human answer came while paused are released once, in request order. The inbox serves what it kept, oldest first, each message once (by its worker, or, for a receive API with no worker, on the thread that resumed). | `test_pause_then_resume_changes_nothing_but_the_lifecycle`, `test_an_answer_deferred_by_a_pause_is_released_once_even_if_the_hold_outlives_it`; RC-14 of the receive API kit |
| L4 | **Abort is final.** The kernel stays stopped (a resume, a pause or a second abort change nothing). The inbox refuses every later message. | `test_an_abort_is_final_and_leaves_no_call_wait_or_hold`, `test_abort_refuses_the_queue_tells_the_senders_and_holds_nothing` |
| L5 | **Abort leaves nothing held.** No hold, call wait, pending call or engine wait in the kernel; no timer and no turn parked for a human in the inbox; the slot of a running turn comes back when that turn ends, as for any turn. A call an abort or a pause interrupted is answered in the ledger as unknown, never as a result. | `test_an_abort_answers_the_tool_call_it_interrupts_as_unknown_like_a_pause` and the tests of L4; `test_abort_drops_a_turn_parked_for_a_human`, `test_abort_does_not_stop_a_running_turn_and_its_slot_comes_back` |
| L6 | **Every message ends once.** Delivered, dropped, refused, or still queued: the counters add up (`enqueued = delivered + dropped + refused + pending`), also across pauses, resumes and an abort. An abort refuses what was queued and tells each sender of an asynchronous message, as for a failed turn. A batch taken out of the queue that cannot be rendered is refused (and its sender told) with its slot released. | `test_every_message_ends_once_under_any_sequence_of_pause_resume_abort`, `test_a_render_that_raises_does_not_leak_the_slot` |

A turn that is already running when the pause arrives is the kernel's to pause: the inbox does not interrupt it. A message the inbox took out of its queue just before a pause starts its turn into a paused kernel, which refuses it (L2), and the turn fails as any failed turn does.

## The agent slot

The slot of an agent (`lib/comm/activation.py`) is idle, active or waiting. The inbox never leaves a slot started when it refuses, drops or fails a message: a slot is taken only for a turn that runs, and given back when it ends, whatever way (`_leave`). The pause adds no state to the slot; a paused agent with a running turn is active, with its queue held.

## The inbox

`ReceiveHost.pause(session="")`, `resume(session="")` and `abort(session="")` take a session, or every session of the host when it is left out.

- `pause`: from then on `_serve_one` takes nothing (the check is made under the same lock that takes a message out of the queue, so a pause that lands between the check and the take is honoured), a `start` or `steer` decision of the receive API becomes a `queue` for an asynchronous message and a refusal for a call.
- `resume`: returns `False` when the session was not paused or was aborted.
- `abort`: refuses the queue, drops the timers and the turns parked for a human, and returns the number of messages refused.

## The scheduler

The LLM scheduler (`llm_scheduler`) gives out slots to model calls: a slot is taken when a call starts and given back in a `finally`, so a call the abort cancels (an exception, a cancelled task) returns its slot. A slot is taken only by a call that is made: a paused kernel makes none (L1).

## Checks

The receive API kit (`mas-ctl verify --plugin receive_api`) holds RC-14: the plugin, behind the real inbox, loses nothing across a pause and serves a queue that grew meanwhile (a plugin that only activates for a short queue fails it). The inbox's own rules are tests in `library-standard/tests/test_receive_host_lifecycle.py`; the kernel's are in `runtime/tests/test_kernel_invariants.py` and `runtime/tests/test_kernel_fidelity.py`; the wiring is in `ctl/tests/test_follow_lifecycle.py`.
