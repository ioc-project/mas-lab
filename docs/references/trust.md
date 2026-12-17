<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# What you can trust, and how we know

A guarantee of MAS Lab is only as good as the way it is checked. This page lists, for the state machines at the core
of the runtime, how each claim is known, from the strongest way to the weakest. It says what is **not** checked as
plainly as what is.

## The ladder

| Level | How the claim is known | What breaks it |
|---|---|---|
| **1. Mechanical** | A program compares the real code with a table, or the table with the design documents, on every run of `task certify-all` and in CI. | The code, the table or the document changes without the others: the check fails, the certificate goes stale. |
| **2. Test** | A named test drives the real code and asserts the behaviour. Each has a mutant test: a deliberately broken copy that must make the check fail, so a check that cannot fail is found. | A test that was never written for the case. |
| **3. Review** | A person read the code against the document. Nothing re-checks it. | The code changes after the review. |
| **4. Assumed** | We rely on it and say so. | Anything. |

## What is at level 1

The tables are in `mas.testkit.machines`; the kit is `machine_conformance` (`mas-ctl verify --plugin dp_scheduler`).

| Claim | Check |
|---|---|
| The scheduler of a design pattern (phases, human answers, pause, resume, abort, steering) behaves as its table says, in every state reached by up to six inputs, and in 400-input seeded random walks beyond. | MC-01, MC-02, MC-06, MC-08 on the real kernel |
| A parallel batch of tool calls with one call held for a human, calls before it in flight and calls queued behind it, across a pause, a resume and an abort, behaves as its table says. | MC-01..MC-08 for `dp_batch` |
| A retry inside a parallel batch is part of the batch: governance asks to retry one of three calls, and the real kernel sends three engine calls, each once, each with the arguments the model gave it, counts the retry, and ends the turn when all return or on a pause or abort. | MC-01..MC-08 for `dp_batch_retry`; MC-15 (no call dropped or sent twice) |
| The activation slot and the timer inbox behave as their tables say. | MC-01..MC-08 for `activation`, `timer_inbox` |
| A timer, the inbox queue and the activation slot, together, behave as one table: a message that arrives while a turn runs waits, and the next turn takes everything that waits as one batch. | MC-01..MC-08 for `host_flow`, on the real inbox and its worker thread |
| The real object keeps nothing a table state does not determine. | MC-05, MC-09 |
| Every file the real object runs is in the hash of its certificate. | MC-13 |
| **Table against documents.** Each input and rule of a table cites the row of `kernel-invariants.md`, `activation-state.md` or `timer-events.md` it encodes. A cited row that does not exist, a rule that cites nothing, and a documented row that no table encodes and that is not on the list of rows left out (with a reason) each fail. | MC-14 |
| **Whole-machine properties.** A turn can always end. A paused machine that stays paused sends nothing. A queued message always has a turn to take it, only the end of a turn takes the queue, all of it, and no message is dropped. No call is left in flight or queued once a turn is idle or after a pause or an abort. | MC-15, read off each table's reachable graph |
| The declared ports between machines match the tables: every link names an output and an input that exist, every input is driven by a link or declared outside (a human, the lifecycle, the clock, the model). | `mas.testkit.machines.ports`; `mas-ctl verify SPEC` brings the machines of the spec's plugins and their links |

## What the checks do not reach

* **Depth.** Sequences are driven to six inputs (eight with `MAS_KIT_DEEP=1`) and by random walks; a fault that needs a
  longer or rarer sequence is not found. Counters are bounded in the tables (two turns, two queued messages).
* **The table is a description.** MC-01..MC-09 show the code equals the table. MC-14 and MC-15 show the table equals the
  documents and keeps their global properties. Neither shows the documents say what is wanted; that is level 3.
* **Rows left out.** `machines/spec.py` lists the rows of `kernel-invariants.md` that are not a machine row, each with its reason
  (a code property, a data property, checked by another kit).
* **Lifecycle across the host.** `host_flow` couples a timer, the queue and the slot. The kernel's pause, resume and abort
  are coupled to the scheduler and the batch tables. A product of the scheduler, the slot and the inbox under a pause
  or an abort is not built: how a pause of the session reaches the inbox is checked by the control tests (level 2), not by a table.
* **Documents are not hashed.** A certificate goes stale when code changes, not when a document does; a changed document is found the next time the check runs (CI runs it on every change).
* **Single process.** A host serving several agents, or a crash between two inputs, is not driven.
* **Real clock.** The tables say what a due timer does, not when; MC-11 checks timing in hundreds of milliseconds.

## What stays at levels 3 and 4

Reviewed, not re-checked: the wording of the documents; that the kernel's governance chain judges every call (checked
by the governance kits for the plugins in it, reviewed for the chain's wiring). Assumed: the operating system's
scheduling and clock, the model providers' behaviour, the Python runtime.

## Reading a result

`mas-ctl verify --plugin NAME` runs every contract the plugin implements (`--kind` narrows it, `--only` picks
invariants); `mas-ctl verify SPEC` reads the certificates of the plugins the spec names and of the machines they bring,
and fails on a violated one or on declared ports that do not match the tables. A guarantee that is not at level 1 is
listed as not checked or a gap, never as holding.
