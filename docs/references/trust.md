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

The machines are specs (YAML, schema `machine/v1`) in `mas/runtime/machines/specs`, and the runtime runs them as they are written (`mas.runtime.machines.spec`); the kit is `machine_conformance` (`mas-ctl verify --plugin dp_scheduler`).

| Claim | Check |
|---|---|
| The scheduler of a design pattern (phases, human answers, pause, resume, abort, steering) behaves as its table says, in every state reached by up to six inputs, and in 400-input seeded random walks beyond. | MC-01, MC-02, MC-06, MC-08 on the real kernel |
| A parallel batch of tool calls with one call held for a human, calls before it in flight and calls queued behind it, across a pause, a resume and an abort, behaves as its table says. | MC-01..MC-08 for `dp_batch` |
| A retry inside a parallel batch is part of the batch: governance asks to retry one of three calls, and the real kernel sends three engine calls, each once, each with the arguments the model gave it, counts the retry, and ends the turn when all return or on a pause or abort. | MC-01..MC-08 for `dp_batch_retry`; MC-15 (no call dropped or sent twice) |
| The activation slot and the timer inbox behave as their tables say. | MC-01..MC-08 for `activation`, `timer_inbox` |
| What outlives a turn is not lost across a checkpoint and a restore: no correlation id is handed out twice, the budget counts the calls the kernel knows of, and a hold keeps the result parked with it. | MC-01..MC-09 for `checkpoint`, on the real ledger, accounting map and holds written as a JSON checkpoint |
| **The kernel table keeps its claims.** `kernel.yaml` says what its rows and its computed fact promise (a retry is bound to the call that failed, a blacklist covers one tool, a steer in a turn ends nothing); a table that breaks a claim is refused when it loads. | `claims` of `kernel.yaml`, `mas/runtime/machines/claims.py`; the mutants in `testkit/tests/test_machine_kit_catches.py` |
| A timer, the inbox queue and the activation slot, together, behave as one table: a message that arrives while a turn runs waits, and the next turn takes everything that waits as one batch. | MC-01..MC-08 for `host_flow`, on the real inbox and its worker thread |
| The real object keeps nothing a table state does not determine. | MC-05, MC-09 |
| Every file the real object runs is in the hash of its certificate. | MC-13 |
| **Table against documents.** Each input and rule of a table cites the row of `kernel-invariants.md`, `activation-state.md` or `timer-events.md` it encodes. A cited row that does not exist, a rule that cites nothing, and a documented row that no table encodes and that is not on the list of rows left out (with a reason) each fail. | MC-14 |
| **Whole-machine properties.** A turn can always end. A paused machine that stays paused sends no answer, call or message (only the `turn_over` that gives back the slot of a message it ignores). A queued message always has a turn to take it, only the end of a turn takes the queue, all of it, and no message is dropped. No call is left in flight or queued once a turn is idle or after a pause or an abort. | MC-15: each machine's `properties` are written in its spec and checked on its reachable graph by the engine that runs it |
| **No dead rule.** Every rule of a table can fire: some state it reaches, with the input in scope, enables it. A rule that never can is wrong or left over. | MC-17 |
| **The host as a product.** The timer, the host flow, the activation slot and the scheduler, walked together: no step is refused, every turn that ends (with an answer or without one) frees the slot, the slot is active exactly while a turn runs, and a queued batch starts the next turn. | `runtime/tests/test_machine_host_product.py` |
| The declared ports between machines match the tables: every link names an output and an input that exist, every input is driven by a link or declared outside (a human, the lifecycle, the clock, the model). | the coupling spec `specs/couplings/host.yaml` (`mas.runtime.machines.coupling`); it also fails a machine that has not exactly one rule for an input in every state it is fed in. `mas-ctl verify SPEC` brings the machines of the spec's plugins and their links, and refuses a plugin whose own `machine.yaml` breaks a rule |
| The tables of `activation-state.md`, `timer-events.md` and `kernel-invariants.md` are written from the specs. | `python -m mas.testkit.machines.docs`; a test fails when a table differs from its spec |
| **Steps are explained beside the kernel, and judged offline.** With `engine.machine_events` on, each step of the kernel is put to the spec `dp_scheduler` (`dp_laws` for a pattern other than react, several calls at once, calls queued behind a held one or a result parked for a human) and written as a `machine_step` event when an input of the spec explains it. Nothing runs a spec while the kernel runs and nothing raises: a step no input explains writes no event, and `mas-ctl trace judge` says so afterwards. | `mas/runtime/machines/steps.py`; `runtime/tests/test_machine_steps.py` |
| **Every step is observed.** With `engine.machine_events: true` (or a list of machine names) in the RuntimeEngine spec (off by default; with it off a step pays one global read and builds nothing) each step a machine takes from its spec is an event `machine_step`: machine, input, the control variables before and after, output, whether it was accepted, and `cause` (the kernel event the step answers). It carries no text, argument or result, like `api_refused`, and goes through the same path as the other events, so it is in `events.jsonl` and the trace exporters. The kernel's own table (`kernel.yaml`) is observed the same way, from the one place that fires its rows: each row that fires is exactly one `machine_step` of the machine `kernel` (`row`, `reads`, `version`, `instance`, `cause`), in the order the rows fired. A transition a plugin takes inside itself (a policy table, a pattern's own states) is not a row of the kernel table and is not covered unless it is a table the engine runs. | `runtime/tests/test_kernel_proofs.py` (events equal rows fired, with mutants); MC-16: for a real object that runs its table through the engine, an input that takes a step with no event fails; `mas/runtime/machines/trace.py` |
| **A run says which tables it ran.** With `engine.machine_events` on, a kernel writes one event `machines_loaded` when it is built (the name, version, canonical sha256 and proof state of each table it runs); a `machine_step` event carries the `instance` of its kernel. Both only add to `events.jsonl`; no existing event changes. | `runtime/tests/test_events_legacy_shape.py` |
| **A run can be judged offline.** `mas-ctl trace judge events.jsonl --machine dp_scheduler` reads the `machine_step` events and says whether each step is one the table allows from the state before it, or the first line where it is not; it refuses a run that loaded another version of the table. A run of another harness is judged through a mapping file, and `cannot judge` is said when the events the mapping needs are missing. | `testkit/tests/test_machine_judge.py` |
| **A table may be certified.** A certificate beside a table (`<machine>.proof.json`, made outside this repository) is read, never trusted blindly: digest equal to the table's, signature of a trusted key. `engine.require_proofs: warn \| refuse` (off by default) acts on a table that is not `proven` or `bounded`. | `runtime/tests/test_machine_proof.py` |
| The engine is as fast as a hand-written step. | `testkit/tests/test_machine_bench.py`: a step and a turn are held to a ratio of the hand-written one |
| **Invariants plug onto properties.** Each property of a whole machine or MAS (`mas_properties.yaml`) names the invariants it needs of each kind on its path and what each assumes of the kernel, with how that assumption is known (tested, reviewed, assumed). `mas-ctl verify` reports it guaranteed only when every plugin on its path certifies them, and names a property no invariant covers. | `catalog.map_problems()` (every named kind, invariant and assumption exists; a property with no invariant is a gap with its reason); `testkit/tests/test_mas_properties.py` |
| **Invariants are themselves tested.** A property of a table names a mutant of the kernel (a slot that never ends a turn, one that forgets its queue, a kernel that ignores a pause) that the invariants it needs must turn red, and the real kernel must pass; a mutant changes the kernel only through the seam `mas.testkit.machines.seam`. `certify-all` fails on an invariant that no plugin runs (the kit's reference plugins run each optional one). | `testkit/tests/test_property_mutants.py`, `testkit/tests/test_vacuity.py`, `testkit/tests/test_reference_plugins.py` |
| **A machine property holds on the machines run together.** The properties written in the spec of each machine are held to every state and step of the machines of an agent wired by the host coupling; a property of a table is guaranteed only if it holds there. Every invariant names a property or is marked `local`. | `testkit/machines/compose.py`; `testkit/tests/test_composed_machines.py`, `testkit/tests/test_mas_properties.py` |

### The machine stack

What a machine needs is derived, never written: the output side of a link owns the transition and the input side joins it, so a machine needs the owners of the syncs it joins. The links of the host form a loop (`host_flow` starts a turn in `activation`, the scheduler's answer ends it in `host_flow` and in `activation`), so the author marks the answer links `feedback: true`; the coupling fails a loop with no feedback marked and a feedback that closes no loop. A machine has no layer of its own: it stands one layer above the highest machine it needs, so putting a machine in between moves the ones above it by itself. The wiring of a machine (its links, who feeds its other inputs, the plugin kinds that bring it) is written in its own file, and the coupling of an agent is assembled from the machines of its wired plugins, so a plugin's machine adds itself and no runtime file lists it.

<!-- machine-layers: host -->
The layers of the machines of `host`, derived from the syncs the machines join (do not edit it here: change a link in a spec and run `python -m mas.testkit.machines.docs --write`). A machine stands one layer above the highest machine it needs.

| Layer | Machine | Needs |
|---|---|---|
| 4 | `dp_scheduler` | `activation` |
| 3 | `activation` | `host_flow` |
| 2 | `host_flow` | `timer_inbox` |
| 1 | `checkpoint` | nothing |
| 1 | `children` | nothing |
| 1 | `dp_batch` | nothing |
| 1 | `dp_batch_retry` | nothing |
| 1 | `timer_inbox` | nothing |
| 1 | `wallet` | nothing |
<!-- /machine-layers -->

## What the checks do not reach

* **Which invariants carry a property.** The map names 51 invariants; the 695 others are marked `local`: checks of one
  kind's own contract that no property of a machine or of the MAS rests on yet.
* **The composition is a walk of a model.** Machine properties are held to the machines of an agent run together from the
  tables, not to the kernel's code (that is MC-01..MC-09). What the host can do is written in the coupling as
  `environment` rules (a steer only when a turn began, a human's answer only when a call is held, a resume only after a
  pause), an approximation of the host: a rule that is too wide hides a missing link, one that is too narrow hides a
  state. A steer that starts an idle run is never fed, because it does not go through the host's flow. The three inputs
  that stop the run (an abort, a terminate, a session ended by governance) are fed only to the walk of the stop
  properties (`stop_is_reached`, `stop_is_final`), which prove that a stopped run reaches the stop state and takes
  nothing further and that nothing is sent after it; the other properties are held without them, or "a turn can end"
  would hold by stopping the run. The walk gives up (`not_checked`) past 30,000 states. In the coupling, both the
  scheduler's `answer` and its `error` end the turn (the kernel does: `ReceiveHost` ends the turn and leaves the slot of
  a failed turn).
* **Reference plugins.** An optional invariant runs on a reference plugin that the kit ships beside the tests, not on a
  plugin a user runs: it shows the invariant can run and hold, not that the plugins in use declare the feature. The
  declared-features check (`testkit/declared.py`) closes part of this: it fails a shipped identity scheme, retrier or
  executor whose class does not declare what its code keeps (today none). Other kinds are not decided from the class.
  The reference sandbox is the OS-backed `confined` one where the machine has it (Seatbelt on macOS, Landlock on a recent
  Linux) and the portable jail otherwise; `certify-all` prints a `NOTE` line naming which one ran, and the jail is
  certified on its own as well. The Landlock case is not exercised in this repository's local runs.
* **Depth.** Sequences are driven to six inputs (eight with `MAS_KIT_DEEP=1`) and by random walks; a fault that needs a
  longer or rarer sequence is not found. Counters have no bound in the spec; the walk of the graph caps them (two turns, two queued messages).
* **The table is a description.** MC-01..MC-09 show the code equals the table. MC-14 and MC-15 show the table equals the
  documents and keeps their global properties. Neither shows the documents say what is wanted; that is level 3.
* **Rows left out.** `testkit/machines/spec.py` lists the rows of `kernel-invariants.md` that are not a machine row, each with its reason
  (a code property, a data property, checked by another kit).
* **The kernel does not run from the scheduler spec.** The spec is the `react` pattern with one tool call at a time; another pattern decides its next phase itself, the batch specs model three calls where the kernel handles any number, and the phase of a step is only known after governance has been asked in the middle of it. The shadow run ties the kernel to the spec; it does not replace the kernel's code.
* **Lifecycle across the host.** `host_flow` couples a timer, the queue and the slot. The kernel's pause and resume are
  walked in the product of the scheduler, the slot and the inbox; an abort, a terminate and a session ended by governance
  are not (see above). How a pause of the session reaches the inbox is checked by the control tests (level 2), not by a table.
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
