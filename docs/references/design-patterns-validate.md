<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Validate a design pattern

A design pattern is a Mealy machine the kernel drives: it reads one ingress symbol and the product state, and returns
egress symbols. The kernel owns everything around it (lifecycle, governance, human holds, the wait table), so a pattern
that keeps to its contract cannot break those. The testkit checks that it does, by running the pattern through the real
driver in scripted worlds and checking what it does against a list of invariants.

## Check a plugin

```bash
mas-ctl verify --plugin design_pattern react
mas-ctl verify --plugin design_pattern my_package.patterns:MyPattern
mas-ctl verify --plugin design_pattern ./my_pattern.py:MyPattern --spec spec.json --json
```

`TARGET` is a registered name, `module:Class` or `file.py:Class`. The command prints one line per invariant (`PASS`,
`FAIL`, `ERROR` when a check could not run; a check outside the pattern's contract is listed apart, with `--details`) and exits 0 when none failed,
1 when one failed or could not run, 2 for a bad command line.

| Option | Meaning |
|---|---|
| `--spec JSON-or-file` | The agent spec to run it under: its `design_pattern.params` and the peers it delegates to (default: two peers, `b` and `c`). |
| `--only DP-05` | Run one invariant (repeatable). |
| `--bad-params '[{"decider": 1}]'` | Params the pattern must refuse (DP-14 is skipped without it). |
| `--reply TEXT` | What the simulated model answers when it is done. A pattern that reads JSON from its model needs its own (default: the word `answer`). |
| `--model react\|single_pass\|cot` | The reference schedule it follows (DP-23); implied by a registered name that is one of them. |
| `--trace-dir DIR` | Write every scenario's run there as JSON, to replay against the specification (see below). |
| `--json` | The report as JSON. |

The checks live in `mas-lab-testkit` (`pip install mas-lab-testkit`). `mas-ctl` runs them as a child process, because a
published package never imports the testkit; `python -m mas.testkit.validate design_pattern TARGET` (or `mas-testkit`)
is the same command without `mas-ctl`. In pytest, subclass the mixin and every invariant becomes a test:

```python
from mas.testkit.contracts.design_pattern import DesignPatternConformance


class TestMyPattern(DesignPatternConformance):
    pattern_class = MyPattern
    bad_params = [{"decider": 1}]  # optional
    trace_model = "react"  # optional: the reference schedule it follows
```

Hooks, all optional: `make_pattern()`, `pattern_name`, `spec()`, `bad_params`, `model_reply`, `trace_model`, `target` (`module:Class`, for
the check that needs a child process).

## The worlds a pattern runs in

Well-behaved (`SCENARIOS`): plain turns; a tool call held for a human, then approved; then blocked; a held tool result;
a provider error under `BLOCK_ON_ERROR` and under `RETRY_ON_ERROR`; a steer; pause then resume; a batch of three
parallel tools with one retried.

Hostile (`HOSTILE`), under a dispatch ceiling (`max_auto_steps` 60): a model that always asks for a tool; a provider that
always fails, under both error profiles; and seven runs where every reply is drawn at random from a corpus (empty, huge,
`APPROVED`, `REJECTED`, malformed JSON, a NUL, an unknown tool, a stop, a delegation, an error).

## Invariants

The id of an invariant is `DP-` and a number. It is assigned when the invariant is written, in the order they were
written, and **never changes and is never reused**: a retired invariant leaves a gap. A report, a mutant test and an
exported trace name an invariant by its id.

| Id | A pattern... | How it is checked |
|---|---|---|
| DP-01 | A pattern has a plugin id and a decide, and steer modes within after/preempt/replace. | Static: the class and its attributes. |
| DP-02 | Every feed ends in exactly one outcome (answer, error or question), never a raise and never busy and silent. | Every well-behaved scenario: the trace of each feed. |
| DP-03 | A step leaves a dp state, and EGRESS_PENDING exactly when an egress is scheduled. | The kernel's ask of the pattern (`pattern_seam.around`) is wrapped; checked after every step of every well-behaved scenario. |
| DP-04 | A pattern is deterministic: two fresh instances fed the same inputs ask for the same calls and end alike. | Two fresh instances, two turns each; the calls asked and the final state are compared. |
| DP-05 | A pattern keeps no state on the instance: what it holds when idle after a turn equals what it held before. | `vars(plugin)` before and after two turns. |
| DP-06 | The product state, dp_data included, round-trips through JSON at every step of every scenario. | JSON round trip of the product state after every feed of every scenario, hostile ones included. |
| DP-07 | A fresh pattern restored from a checkpoint taken at a hold finishes the turn as the uninterrupted one does. | Checkpoint at a held tool call, a fresh pattern restores it, the hold is approved. |
| DP-08 | A pattern reads no wall clock and no randomness (time only through an injected _clock, no uuid or random id). | `time`, `random`, `uuid1`, `uuid4`, `os.urandom` and `os.getenv` are guarded while scenarios run; a call from the pattern's own module or library is a hit. The kit pins `_clock` (or `clock`) and `_uuid` when the pattern has them: an id comes from `_uuid`, never from `uuid` directly. |
| DP-09 | A pattern never assigns a field the kernel owns (lifecycle, governance, human holds, waits). | Static: the source of the pattern's modules (not the runtime's) is scanned for assignments, `setattr` and aliases of `q` to a kernel-owned field. |
| DP-10 | Every call the pattern asks for is judged by governance, and a blocked tool is never run. | A spy at the end of the governance chain sees every call; a blocked tool must not reach the engine. |
| DP-11 | A turn starts clean: a user input or a steer from idle clears the turn scope, and turn two asks as turn one did. | Turn-scoped fields are dirtied and a user input or steer starts a turn; turn two must ask what turn one asked, unless the pattern says its run spans turns (`RUN_SPANS_TURNS = True`: a protocol run, which a second task waits for). |
| DP-12 | A return nobody waits for (stale, duplicate or unknown id) is ignored: no egress and no change. | A return with an unknown id at idle. |
| DP-13 | Inputs in any order never make the pattern raise or leave a state that cannot be checkpointed. | Seeded random sequences of 12 inputs, 8 rounds. |
| DP-14 | Params the pattern cannot run with are refused when it is configured (an unknown param under `strict_params`, and any `bad_params`). | An unknown param with `strict_params: true` must be refused when the kernel is configured, and so must each of `bad_params`. Without `strict_params`, `react` and `single_pass` log a warning once and ignore an unknown param. |
| DP-15 | A pattern ends its turn however the model and the provider behave: under the dispatch ceiling, no hang and no loop. | Hostile scenarios under a dispatch ceiling of 60 and a 60 s watchdog: a model that always asks for a tool, a provider that never recovers, random replies. |
| DP-16 | A reply that is empty, huge, malformed or out of phase never makes the pattern raise or leaves it without an outcome. | The same hostile scenarios: no `PLUGIN_ERROR`, and every feed ends in an outcome or idle. |
| DP-17 | A fresh pattern restored from a checkpoint taken after any step carries on exactly as the uninterrupted run does. | After each step k of three scenarios a fresh pattern is restored from the JSON checkpoint; the run must end as the uninterrupted one. |
| DP-18 | A return that was already applied, or belongs to an earlier turn, is ignored: no egress and no change. | Every applied engine return is fed again, at a hold and after the turn. |
| DP-19 | A pattern keeps no state in module or class variables, which no checkpoint holds. | Module-level and class-level lists, dicts and sets of the pattern's modules, compared before and after. |
| DP-20 | A pattern is deterministic across processes: set and dict order from the hash seed changes nothing. | Two child processes with `PYTHONHASHSEED` 1 and 2 run the same turns and print a digest. Needs a `module:Class` target. |
| DP-21 | Every call the pattern asks for is one the kernel registered a wait for (egress only through helpers). | After each step, every call asked has a wait in the kernel's table. |
| DP-22 | Every step is one the scheduler of the pattern allows, and rests only in IDLE, CTX_BUILD or AWAITING_INGRESS. | Every recorded step against the scheduler model: the phase it ends in and the phases it may go through. |
| DP-23 | After a model reply the pattern asks for what its reference schedule says (react, single_pass, cot). | Only with a reference `model` (react, single_pass, cot): what is asked after a model reply, from the model's own rules. |
| DP-24 | Params of the wrong type or shape never make a turn raise: they are refused or ignored. | Params of the wrong type or shape: refused when configured, or ignored; never a failure in the middle of a turn. |
| DP-25 | A timer a pattern arms has an id and a finite delay of zero or more: timer_set(id, after_s), timer_cancel(id). | Every `timer_set` and `timer_cancel` call the pattern asks for, in every scenario. Holds for every pattern: one that declares no timer (`ARMS_TIMERS = False`) must ask for none. |
| DP-26 | A timer message (agent to itself, its id as text), alone or beside a peer's, in either order, is handled. | After a turn that armed a timer: the timer's id, then a peer message, the reverse, the id twice, and an id nobody armed; each ends in one outcome and a state that survives a checkpoint. Outside the contract of a pattern that does not declare `ARMS_TIMERS = True`. |
| DP-27 | A pause then a resume, however long, continues as the uninterrupted run; paused, the pattern asks for nothing. | A turn paused at a held call and between two turns, then resumed with the clock moved on; what it asks, says and ends in is compared with the run that was never paused. |
| DP-28 | A steer does what its mode says: after starts a clean turn, preempt restarts the open turn, replace drops it. | A steer in each mode the pattern declares (`STEER_MODES`): after from idle, preempt and replace while a model call is open; the answers, the words said and the calls asked against a plain run. Outside the contract of a pattern whose `STEER_MODES` names no mode; a pattern that declares modes and lets none be tried fails. |
| DP-29 | A timer the pattern armed is still its own after a turn the kernel ended: its message gets the same answer. | Turn one with the model's second call failing, against one that finishes; the timer's id is then sent as a message to both: same outcome, and no timer cancelled that the finished run kept. Outside the contract of a pattern that does not declare `ARMS_TIMERS = True`; a pattern that declares it and makes no model call fails, as the kit ends a turn by failing a model call. |
| DP-30 | A pattern with a round bound stops at it when the model always asks for another round. | A model that always asks for a tool, with the dispatch ceiling raised: model calls in one turn at most its bound. Outside the contract of a pattern that declares no round bound (`ROUND_BOUND`, or `max_rounds` given to the kit). |
| DP-31 | The pattern mints no correlation id and calls no engine itself: ids come from the kernel, calls go out as egress. | Every engine call is watched for a caller in the pattern's own package, and every call asked for must have an id the kernel allocated. |
| DP-32 | A pattern that plays a role in a protocol rejects a message out of schema or out of phase and never applies it. | The declared protocol: a run where every party keeps to it must apply something and reach every phase; then each declared bad reply, in its phase, must not be applied. Outside the contract of a pattern that declares no protocol (`protocol_conformance`). |
| DP-33 | After an abort, and after a pause for the calls it interrupts, every tool call on the ledger has a result row and none has two. | A call running, a batch running and a call held for a human, each hit by an abort, a pause, a pause then an abort and two aborts; the ledger is read as the model would see it (a pause keeps a held call open). Outside the contract of a pattern that declares `SENDS_TOOL_CALLS = False`; one that declares it and sends none fails. |
| DP-34 | A human's answer for a request nobody asked about changes no state, running or paused, and the open request is still answered as if it had not come. | An invented id and an id already answered, at a held call, running and paused; the state and the outcome are compared with a run without them. Outside the contract of a pattern that declares `SENDS_TOOL_CALLS = False`; one that declares it and sends none fails. |
| DP-35 | While paused, a later stricter answer to a held call wins (block over skip over approval); an equal or milder one never replaces the first. | Every ordered pair of approval, skip and block given while paused, then a resume; the answer the kernel keeps and the run after the resume are compared with the run of the winning answer alone. Outside the contract of a pattern that declares `SENDS_TOOL_CALLS = False`; one that declares it and sends none fails. |

Time is the one input a pattern may read besides the event, and only through an injected `_clock` attribute: the kit pins
it. `state_machine` reads time for its `elapsed` signal this way, and shares its clock with every child pattern and region.

Every invariant has a deliberately broken pattern in `testkit/tests/test_design_pattern_kit_catches.py` that turns it red
(DP-14 and DP-23 are checked with the hook they need), and every registered pattern passes all of them, as do state
tables that compose (a child pattern, a nested state machine, parallel regions, a signal).

## The reference schedule

`mas.testkit.contracts.dp_model` describes the design pattern machine: the scheduler's phases and edges, what one
step may do to the phase for each kind of input, and what a pattern asks for after a model reply (`react`: a tool call
asks for a tool call, a delegation for a memory or transport call when enabled, a model call for another, a stop for
nothing and ends the turn; `single_pass`: nothing, whatever the reply says; `cot`: like `react`, except that a stop
before the last reflection pass asks for another model call). The recorder keeps every kernel step (the input, the phase
before and after, the calls asked, whether a wait was waiting for the return); DP-22 and DP-23 check it against the model.

`--trace-dir DIR` writes each run as JSON (`<pattern>.<scenario>.json`: the config, and for each step its `kind`, `ingress`,
`dp_before`, `expect_dp`, `matched`, `cot_pass` and `egress`). A run exported this way is a plain file that can be replayed against a reference schedule.

## Related

[Kernel invariants](kernel-invariants.md): what the kernel keeps whatever a pattern does (a paused kernel asks for
nothing, governance verdicts, the lifecycle).
