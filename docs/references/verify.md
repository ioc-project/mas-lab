<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Verify a spec

`mas-ctl validate` and `mas-ctl verify` answer different questions. `validate` asks whether a file is well-formed
against the schemas. `verify` asks what the plugins a spec names guarantee; with `--plugin NAME` it checks one
plugin against the invariants of every contract it implements.

`mas-ctl verify` says what is guaranteed about an agent spec, from what the testkit found when it checked each plugin
the spec names, confronted with a catalogue of properties. It never guesses: a plugin is checked, not yet checked, or of a kind the kit has no contract for, and a property no check covers is listed as a gap.

```bash
mas-ctl verify agent.yaml                  # use the certificates already kept
mas-ctl verify agent.yaml --run            # check the plugins that have none (or a stale one), and keep theirs
mas-ctl verify agent.yaml --strict --json  # also fail when a plugin is not known to hold, for CI
mas-ctl verify agent.yaml                  # only what is wrong, then one line of totals
mas-ctl verify agent.yaml --gaps           # also what is not checked, with the kind of gap
mas-ctl verify agent.yaml -v               # every guarantee in words, and the composition by class
mas-ctl verify agent.yaml --require turn_closure --require security   # fail unless these hold everywhere they apply
mas-ctl verify agent.yaml --complete       # also fail when a property is only a known gap
mas-ctl verify agent.yaml --details        # the message of each violated invariant
mas-ctl verify agent.yaml --trace          # the command that prints each failing trace
```

For each agent the report lists every plugin the spec names (design pattern, context manager, assembler, receive
API, governance, observability, system plugins):

| State | Meaning |
|---|---|
| `GUARANTEED` | A valid certificate: its invariants hold. The ones that could not be checked are listed with the reason. |
| `VIOLATED` | A valid certificate in which an invariant fails. The command exits 1. |
| `UNKNOWN` | No certificate (run it with `--run`), a stale one (the plugin, the kernel code it exercises or the checks changed since), or a kind that has no contract yet: nothing about it is checked. `--strict` exits 1. |
| `PROBLEM` | A need the spec does not meet, such as a design pattern whose card needs the `timer` system plugin. The command exits 1. |

A plugin named by `{type, ref, params}` is a custom plugin: it is checked the same way and marked `(custom)`.

## The catalogue

`mas.testkit/catalog/contracts.yaml` is the one list of what is promised. For each plugin kind it names the resource the
contract protects, the machine it is (`mealy`, `state`, `function`, `wrap`), the slots of a spec it fills, and its
**properties**. A property is a sentence ("a restored plugin continues as the one it came from") tied to the kit
invariants that check it, or, when nothing checks it yet, to a `gap` that says why. `verify` reads a plugin's
certificate against it and gives each property one state: `guaranteed`, `violated`, `not_checked` (the invariant could
not run, with the reason), `not_applicable` (the plugin's certificate holds none of its invariants: it has no timer, no
ceiling, no identity) or `gap`. Spec-level properties (every need a plugin states is met, one design pattern) are
listed the same way. Plugin categories the kit has no kit for are in an `uncovered` ledger with the reason, so the
distance to full coverage is a list, and a test fails if an invariant is in no property or a category is in neither
place.

### Properties of a whole machine or MAS

`mas.testkit/catalog/mas_properties.yaml` ties the invariants to what they are for. A property of a whole machine
("a turn can always end", "a paused machine sends nothing") or of a whole MAS ("every call is judged", "a restored
session continues as the uninterrupted one") lists, for each kind of plugin on its path, the invariants it needs and the
assumption each makes of the kernel. Each assumption is declared once with how it is known: `tested` (a test drives the
real code), `reviewed` (a person read it) or `assumed`. `verify` reports the property as `guaranteed` only when at least
one plugin of the spec is on its path and every plugin on it has a valid certificate in which each needed invariant holds
(the machines of the agent count for `machine_conformance`); it is `violated` when one fails, `not_checked` when a plugin
on the path has no valid certificate or an invariant was skipped, and `off_path` when no plugin of the spec is on it
(nothing is claimed: only the kernel's defaults are). A property no invariant covers is a `gap` with its reason and is
printed by name in every report, never left out. `-v` shows what each guarantee rests on, and `--require mas.NAME` asks
for one.

```
$ mas-ctl verify agent.yaml -v
  mas guaranteed  every_call_judged: Every call an agent makes is judged by governance, and a blocked tool is never run.
      rests on: kernel_judges_every_call (tested)
  mas gap/open    <a property no check covers yet>: <why, and what kind of gap>
```

Every invariant of every kit either names a property in that file (56 today) or is marked `local` (694): it checks the
contract of its own kind, which the kernel and the other plugins rely on, and no property of a machine or of the MAS rests
on it yet. The mark is a `local:` section of the file: one default per kind, with the number of invariants it covers, and
an explicit list for single invariants with their own reason. `catalog.problems()` fails an invariant that is neither,
and a kind whose count no longer matches, so an invariant added to a kit is placed on purpose; `catalog.supports(kind, id)`
lists the properties an invariant supports and `catalog.local_reason(kind, id)` why it is local.

**The whole team (`--mas`).** Four properties are about a team, not one agent, and are checked only when asked:
`mas-ctl verify TEAM.yaml --mas` (default off; without it each of them is `not_checked`, listed by `--gaps`). The
checks read the machine tables each agent's plugins ship, the `carries:` wiring, the `communication.peers` edges (with
their link) and who waits for whom; each walks one table once and then reasons over the edges, so the work is linear in
the agents and edges, with no product of tables. Each result is typed: `proven` (the analysis is complete), `bounded`
(complete within the counter bound it names: a `nat` is walked up to its `check_bound`, printed next to the result),
`unproven` (it could not conclude, for example a peer the team names was not given) or `violated` (with the witness).
`unproven` and `violated` both exit 1: a check that cannot run is a failure, never a skip.

| id | property | what it checks | a kit mutant that breaks it |
| --- | --- | --- | --- |
| WM-1 | `delegated_budget_conserved` | on every send the carried number leaves one part of the table's ledger (no longer held) and enters another (handed on), the total unchanged; on every receipt the total grows by exactly the carried number | the slice that travels is one less than what the table took out |
| WM-2 | `team_tokens_conserved` | each table conserves its own total, no receipt is ever refused (the sender gave the grant up, so a refusal loses it), nothing but a send or a receipt moves the hand-on and received accounts, every number sent has a table that takes it; the inputs that add to the total are listed as the host's funding | a table that turns a grant down |
| WM-3 | `cross_agent_order` | a table whose result depends on the order of two carried receipts (found by trying both orders from every state) has one sender, over a link that claims `ordered` or from an agent that waits for each answer; two senders to it race | a second sender to an order-sensitive table |
| WM-4 | `no_team_deadlock` | no ring in the wait graph of the delegation edges (all rings, one pass), and no ring of agents that each need a grant from the next before their table lets them send | each of two agents waits on the other |

Together WM-1 and WM-2 give the team's conservation law by composition: every table conserves its total, every edge
balances, only a send or a receipt moves what crosses an edge, so what the agents hold, hand on and spend, plus what is in
flight, is what the host funded. The kit (`mas.testkit.contracts.whole_mas`, WM-1 to WM-5) runs each check on a
reference team and on the mutant above, and WM-5 holds a missing agent to be `unproven` for every check; `--mas --run`
runs it and reports it as `whole MAS kit`. The properties are in `mas_properties.yaml` with `whole_mas:` naming the
invariant, the assumptions they rest on (a transport that adds, loses or reorders messages against what a link claims is
outside the check) and no gap.

```
$ mas-ctl verify team.yaml --mas
whole MAS (2 agent(s), 1 edge(s))
  WM-1 bounded   delegated_budget_conserved within {'budget': 3}: 2 carried number(s): each send hands on what ...
  WM-2 bounded   team_tokens_conserved within {'budget': 3}: 2 table(s) conserve what they hold, ...
  WM-3 bounded   cross_agent_order within {'budget': 3}: 2 receiving table(s): 0 depend on the order ...
  WM-4 violated  no_team_deadlock: agents wait for each other: planner -> researcher -> planner
```

What it does not check (`-v` lists them): a `nat` beyond its bound; that two tables count in the same unit (they carry
the same name); the order of messages that carry no state; waits that come from what a model chooses, not from the
spec's delegation style and send API; the order over a link whose plugin declares no capabilities (`unproven`).

**Provenance across delegation.** The property `provenance_across_delegation` says that every event a child agent
emits (a sub-agent, an agent over A2A, SLIM or MCP) can be traced to the parent event that caused it. It is `tested` at
the level of the plugins and of one composed run, and rests on two stated assumptions, not proved.

| what | where it holds | the invariant or test |
| --- | --- | --- |
| A send in a trace arrives in that trace (two traces at once do not mix) | every link, bare or in a stack | AC-22 |
| The stack stamps a child `traceparent` on each send and says it to the link (`bound_send_traceparent`) | `Stack.asend` | AC-07, AC-22 |
| The send, the receipt and the completion of a message each carry `trace_id`, `span_id` and `parent_span_id` | transport events of the local, A2A and SLIM protocols and of MCP (`mas.runtime.transport.emit.with_provenance`) | `library-ioa/tests/test_provenance_across_delegation.py` |
| A call to an MCP tool carries a child `traceparent` in the request's `_meta`; the tool runs in it | the MCP client and server | the same test file |
| A step of the kernel names the span of the message that caused its turn (`parent_span_id`) | `TransitionEvent`, the native records and the span attribute `mas.parent_span_id` | OB-17 |
| A hop that cannot carry headers is refused (`provenance.not_carried`) or, with `untraced: report`, sent without the trace and recorded as a `provenance_not_carried` event | the stack | AC-23 |

A judge rebuilds the causal tree from the written events alone: one root per trace (the `ingress` event of the request),
every cause named is the span of an event in the file, every event reaches the root. The composed test runs three agents
(the request, then the local protocol, then A2A on a loopback port) and the judge passes; dropping the header in the A2A
codec, not writing the root, or not tying events to their cause each turn the judge red.

What stays assumed: a transport that rewrites or invents a `traceparent` (`transport_carries_the_trace`, outside the
kit: the chain is wrong at that hop and nothing can tell), and the kernel recording the events of a turn from the context
the host bound for it (`kernel_runs_a_turn_in_the_hosts_context`, reviewed). The ids are unauthenticated claims of the
caller, as the headers are: they join events, they do not prove who sent them (use the identity layer for that). An agent
card fetch is not caused by a message and carries no trace. Where carried state is used, its packets record the digest of
the signature next to the trace and cause of the message that carried them (`Sender.provenance`, `Receiver.provenance`),
so the signing chain can be followed from the same file; the signature does not cover the trace.

**Machine properties hold on the composition.** A `machine` property lists the properties of the machine specs that carry
it (`machine_properties`, such as `host_flow.no_message_is_dropped`). The invariants say each machine keeps them alone;
`verify` also walks the machines the agent brings run together, wired by the host coupling, feeding every input the outside
may give and delivering what a machine says along the links, and holds each property to every state and step of the whole
(`testkit/machines/compose.py`). The property is guaranteed only if it holds there too; a failure names the machine and a
state, and a walk that does not end within 30,000 states claims nothing (`not_checked`). Machines with no link between
them are walked on their own. What the host can do is written in the coupling as `environment` rules, one expression per input over the
variables of the machines (`host.yaml`: a steer only while the slot is active, a human's answer only while a call is held,
a resume only after a pause); an input a rule forbids is not fed, so a missing link is no longer hidden by an input the
host would never give. A rule is an approximation of the host, and a steer that starts an idle run is never fed. Three
more rules are named gaps of the tables, not walked: a pattern that fails taking the text of a turn is not fed (its table
says `error` and ends no turn; the host leaves the slot in a `finally`), no turn begins while a delegation is open or
the run is paused (the slot tells the pattern only of the first turn it counts, and a paused pattern drops a user
message), and neither a pause nor a delegation is fed while a message waits (ending the turn would start the queued one
at once).

The three inputs that stop the run (an abort, a human's terminate, a session ended by governance) are not fed to the main
walk, or "a turn can end" would hold by stopping the run. A property marked `with_stops` in the map is held on a second
walk that feeds them: `stop_is_reached` (the run can be stopped) and `stop_is_final` (a stopped run stays stopped and
nothing is sent after it). The scheduler's `answer` and its `turn_over` signal (a turn that ends without an answer) both end the turn in the coupling.

**The mutants.** A `machine` property also names a mutant of the kernel (`tests/test_property_mutants.py`) that its
invariants must turn red, so an invariant that cannot fail is found. A mutant changes the kernel only through the seam
`mas.testkit.machines.seam`: `slot_step` (how the activation slot answers an event) and `lifecycle_step` (how the kernel
answers a lifecycle event: it asks the row of the kernel's own table, `kernel.yaml`), each a context manager that puts a
replacement in place and takes it out. The kernel runs all its tables, the lifecycle included; a change of how it does
so changes the seam and nothing else.

**What the kernel is known to do.** The assumptions the properties rest on are declared once in the catalogue. Tested
(a test drives the real code): `kernel_runs_its_tables`, `kernel_applies_pause`, `kernel_serves_arrivals` (every symbol,
in every state, fires a row or asks the pattern), `kernel_judges_every_call` (kernel-invariants 39), `kernel_keeps_secrets_out`
(41, for what a tool call carries through the kernel) and `kernel_observes_every_row` (38: each row that fires is one
`machine_step`, which the property `every_step_observed` rests on). Reviewed: `kernel_runs_a_turn_in_the_hosts_context`
(a task the kernel starts for a turn runs outside the host's context: a named gap). Assumed, outside the kit: what a
transport does.

**Core machines.** In the catalogue, `machines:` of `machine_conformance` flags each machine `core: true` or `core: false`
with its reason. The core machines are the ones the runtime cannot run without: `activation` (the slot that holds a turn),
`host_flow` (the inbox, the timer and the slot), `timer_inbox` (every arriving message) and `dp_scheduler` (the phases of
every turn). `children`, `dp_batch`, `dp_batch_retry` and `wallet` come with an optional feature. A core machine is
brought by a plugin kind (a receive API for the first three, a design pattern for the scheduler). With
`engine.require_core_machines: true` in the RuntimeEngine spec (off by default), `mas-ctl verify` fails an agent that does
not bring one and prints `core machine missing: NAME`; off, the missing ones are only in the JSON (`core_missing`).

**Proofs.** A table may have a proof file beside it, `<machine>.proof.json`: the result of a check made offline, signed by
a key of `config/trusted-keys.yaml` and bound to the digest of the table. It is optional. `mas-ctl verify` reads one per
table of the agent and gives each a state in the JSON (`machines.proofs`): `proven` or `bounded` (the file is for this
table and its signature holds; `bounded` states the bounds, printed with `-v`), `unproven` (no file: the default, nothing
is said and nothing fails), `changed` (the file is for another digest: the table was edited after it was checked) or
`invalid` (unreadable, unsigned, untrusted key, or a refuted result). `changed` and `invalid` always fail and print
`proof NAME: changed PROBLEM`. `--require-proofs warn|refuse` (or `engine.require_proofs` of the RuntimeEngine spec; off by
default) also lists the tables with no file (`warn`) or fails on them (`refuse`). A table a plugin ships is read as
`unproven`: its proof file has no place yet.

### Class, tier and severity

Every property, a gap too, has three labels. `catalog.problems()` fails a property without a `tier` or a `severity`.

- **class** is the type of issue: `structure` (shape of declarations and values), `safety` (a wrong result), `liveness`
  (a run that hangs, loops or never ends), `determinism` (same inputs, same outputs), `mealy` (state is only what the
  snapshot holds), `isolation` (two users, sessions or calls do not touch each other, nor the caller's inputs),
  `security` (a secret, a boundary or a restriction), `resilience` (a failure, damage or a limit is survived).
- **tier** says how strong the check is: `sanity` (one call with bad or odd input is refused or handled, the shape of
  values), `contract` (the post-condition of one call on valid input, what common plugin tests would check),
  `invariant` (needs a sequence, a snapshot and restore, or state: ceilings over a restore, resume equals
  uninterrupted, nothing outside the snapshot), `composition` (holds for the agent as a whole and needs the kernel or
  several parts).
- **severity** says how bad a violation is. `high`: it can leak a secret, write or read outside a boundary, lose or
  corrupt saved data, bypass a declared restriction, or hang or loop a run. `medium`: wrong or duplicated behaviour a
  normal user can hit, unbounded resource use, a silent misconfiguration, a wrong context to the model. `low`: a crash on
  malformed input with no wider effect, a cosmetic or telemetry shape.

The labels are a judgement made once per property and reviewed in the catalogue; `evaluate` rows, `verify` JSON and the
certificates carry them (a certificate holds counts of its kind's properties by severity and tier, by state).

## Rating

`mas-ctl verify -v` and its JSON (`rating` on each plugin and on each agent) give a reliability rating computed in
`mas.testkit.rating`. It rates a spec; a plugin on its own is compliant or it is not (see the certificates below).

- Weights: high 5, medium 3, low 1.
- **score** = weight of the guaranteed properties over the weight of every property that applies (a gap of kind
  `not_applicable` is left out, and so is a property none of whose invariants is in the plugin's contract). A
  `violated`, `not_checked` or `gap` property is never passed.
- **coverage** = weight of the properties that were checked (guaranteed or violated) over the same total. It is kept
  apart so a plugin with few checks is seen as such; `checked_score` is the guaranteed share among the checked ones.
- **grade**: A at 90 or more, B at 75, C at 60, D at 40, E below. A violated `high` property caps the grade at D,
  whatever the share.
- **subscores** by class, tier and severity use the same score and coverage over the subset (security at 100%, mealy at
  80%, ...).
- A spec is rated by its weakest link: per class, the lowest class score among the plugins that carry the class, and the
  plugins under 90 that drag it down; the spec grade is the worst plugin grade.

Default `verify` output stays short: the rating of the spec, and the plugins that drag it down.

What the rating says: how much of what the catalogue promises, weighted by the cost of breaking it, the checks of the
plugin hold. What it does not say: it measures the checks that exist, not absolute reliability. A property nobody wrote
is not in the denominator, a weak invariant raises the score as much as a strong one, the severities are a reasoned
judgement and not a measurement, and a high coverage with a high score is the only reading that deserves trust.

## The code is the machine

A check of a Mealy machine says nothing about a plugin that keeps state the machine does not have. Each kit therefore
asks one thing besides the cases: that a plugin which has served other calls answers like a fresh one, and a plugin
restored from its snapshot like the one it came from (SP-07, RC-08, GV-08, CM-07, CP-03, CS-07, and DP-05 to DP-07 for
patterns). What the kit checks is then the transition function the contract describes, not an object with a memory.

## Certificates

`mas-ctl verify --plugin KIND TARGET --certify` (and `verify --run`) keep one JSON file per plugin and params at
`$MAS_CACHE/certificates/KIND/NAME-HASH12.json` (default `~/.cache/mas/`); `mas-ctl plugin certificates` lists them with
their state. A certificate (`mas-lab/certificate/1`) holds:

- **who**: kind, plugin name, registry URN, class, package and version, `custom` or not, the target and the params;
- **what it depends on**: a hash of the plugin's source folder, of the kernel code its contract exercises, of the kit's
  own checks and of the params, with the runtime and testkit versions;
- **what was found**: every invariant's verdict and detail;
- **an id**, `sha256:` over the three, so a changed file is detected. It is tamper-evident, not signed.

It is `valid` when every hash recomputed now equals the stored one and the id matches; `stale` when the plugin, the
kernel code, the checks or the params changed (it is never trusted, only replaced by a new run); `invalid` when the id
does not match; `missing` when there is none. A certificate is evidence from tests in the worlds the kit builds, not a
guarantee for other worlds.

## Contracts the kit has

Every plugin category of the registry has a kit. The table is generated from the catalogue: invariants of the kit,
properties a spec can be guaranteed (checked by an invariant) and gaps (named, with the reason nothing checks them yet).

<!-- contract-kinds -->
| Kind | Invariants | Properties checked | Gaps | What it protects |
|---|---|---|---|---|
| `admission` | 12 (AD-01 to AD-12) | 8 | 0 | when a run of an experiment may start, so that the runs in flight stay within what the endpoint accepts |
| `agent_comm` | 25 (AC-01 to AC-25) | 22 | 0 | the link an agent uses to send a message to another agent and get its answer |
| `agent_directory` | 11 (DR-01 to DR-11) | 8 | 0 | a registry mas-ctl lists agent records in (search, publish and withdraw a record) |
| `agent_expose` | 10 (AE-01 to AE-10) | 10 | 0 | the face an agent shows to its callers, an application that serves its card and takes its messages |
| `agent_loop` | 14 (AL-01 to AL-14) | 13 | 0 | the seam between a task a host hands over and the loop that runs it (the kernel, or an external harness) |
| `analyzer` | 10 (AN-01 to AN-10) | 9 | 0 | the report on a merged results tree, produced after the runs by any process that has the tree |
| `artifact` | 13 (AR-01 to AR-13) | 12 | 0 | a thing a run leaves behind, with its place, its format and its live stream |
| `assembler` | 14 (AS-01 to AS-14) | 12 | 0 | the prompt an agent sends to its model, assembled from the history, the memory and the skills within the token budget |
| `authorizer` | 11 (AZ-01 to AZ-11) | 8 | 0 | who may talk to an agent once the identity scheme has verified who they are |
| `call_layer` | 22 (CL-01 to FB-10) | 15 | 0 | the next call of the pipeline (model call, tool call), wrapped |
| `checkpoint_store` | 12 (CS-01 to CS-12) | 9 | 0 | the snapshots a session can be restored or backtracked to |
| `codec` | 14 (CO-01 to CO-14) | 13 | 0 | the artifacts (events, traces) a pipeline writes to and reads from a store |
| `comm_pattern` | 7 (CP-01 to CP-07) | 4 | 0 | who a send goes to (the members of a group) |
| `command_executor` | 7 (CX-01 to CX-07) | 7 | 0 | the code that serves a command the kernel gives and answers it as messages |
| `context_host` | 8 (CH-01 to CH-08) | 8 | 0 | the transcript, the working memory and the archive of one agent, held for the driver and saved by the session as a value |
| `context_manager` | 8 (CM-01 to CM-08) | 5 | 0 | the conversation history the model is shown |
| `control_protocol` | 10 (CP2-01 to CP2-10) | 9 | 0 | the wire on which an outside client drives a running agent system through its control object |
| `design_pattern` | 36 (DP-01 to DP-36) | 24 | 0 | the agent's control loop, which decides what to ask next |
| `engine` | 7 (EN-01 to EN-07) | 5 | 0 | what runs the model and tool calls the kernel asks for |
| `engine_tool_provider` | 14 (ET-01 to ET-13) | 11 | 0 | the tools that run another agent (delegate to a peer, spawn a child), and the children they start |
| `eval_metric` | 10 (EM-01 to EM-10) | 8 | 0 | the score of one run, written next to the other metrics of an evaluation |
| `execute_sandbox` | 14 (XS-01 to XS-14) | 9 | 0 | the host's directory and environment while a tool body runs after governance said ALLOW |
| `executor` | 12 (EX-01 to EX-12) | 11 | 0 | one attempt at a run, its deadline, and the verdict the retrier and the result file are built from |
| `framing_layer` | 11 (FL-01 to FL-11) | 10 | 0 | the frame a protocol puts round the text of a message above the identity layer, written on send and read on receive |
| `governance` | 20 (GV-01 to GV-20) | 16 | 0 | what is allowed, judged at every call and every engine return |
| `governance_judge` | 11 (JUDGE-01 to JUDGE-11) | 9 | 0 | the one door to governance that the kernel asks about a call, a return, an approval and a ceiling |
| `hitl_contract` | 12 (HC-01 to HC-12) | 10 | 0 | the question a tool asks a human and the answer that resumes the agent |
| `hitl_responder` | 9 (HR-01 to HR-09) | 8 | 0 | the answer to a question the kernel asked a human |
| `identity_scheme` | 58 (IS-01 to IS-58) | 11 | 0 | the identity an agent presents, verifies and delegates (wallet, verifier, evidence) |
| `library_catalog` | 7 (LC-01 to LC-07) | 7 | 0 | which apps, datasets and tools the manifest libraries hold and where each one is, read when a library reference is resolved |
| `lifecycle_hook` | 9 (LH-01 to LH-09) | 8 | 0 | what mas-ctl calls when an exposure or a run opens or closes (a record, a route), built from a row of the infra |
| `llm_provider` | 18 (LP-01 to LP-18) | 14 | 0 | the model a turn asks, an answer to a conversation in the shape the engine reads |
| `machine_conformance` | 16 (MC-01 to MC-17) | 15 | 0 | the Mealy machines of MAS Lab (the scheduler phases, a parallel batch of tool calls, the activation slot, the timer inbox, the host flow that couples a timer, the inbox queue and the slot, the children an agent spawns, and the wallet behind the identity API) as specs (YAML, schema machine/v1) that the runtime runs as they are written and the code is checked against |
| `memory` | 33 (ME-01 to ME-33) | 26 | 0 | what an agent remembers between turns and sessions (episodic, semantic, procedural) |
| `model_catalog` | 9 (MC-01 to MC-09) | 7 | 0 | what is known of each model (window, price, modalities, settings), read at every model call |
| `model_router` | 8 (MR-01 to MR-08) | 4 | 0 | which served model gets each model call (the choice is a name; the call goes out as it always did) |
| `object_store` | 13 (OS-01 to OS-13) | 8 | 0 | immutable blobs under the sha256 of their bytes (the archive of a conversation, later checkpoints) |
| `observability` | 17 (OB-01 to OB-16) | 15 | 0 | a sink that records what the run does, beside the kernel log |
| `policy_compiler` | 10 (PC-01 to PC-10) | 8 | 0 | a team-level policy (who may delegate or send to whom, the budget slice of each delegation, ordered and approved steps), compiled once into the tables, carries and peers of every agent |
| `policy_importer` | 10 (PI-01 to PI-10) | 8 | 0 | a customer's policy or workflow document, read once and turned into the tables (machine/v1) the runtime runs as vetoes on the scheduler's hooks |
| `provider_directory` | 10 (PD-01 to PD-10) | 6 | 0 | what each provider serves, from where and when it was learned (the discovery a route table is built from) |
| `receive_api` | 15 (RC-01 to RC-15) | 11 | 0 | what happens to a message that reaches the agent (queue, start a turn, steer, forward) |
| `related_state` | 12 (RL-01 to RL-12) | 11 | 0 | the workspace files a session works in, kept beside the checkpoint by a pointer and put back on restore |
| `resource_probe` | 7 (RP-01 to RP-07) | 4 | 0 | the peak memory and CPU time the host reports for the process and its ended children (the sys_stats record, the resource_limit plugin) |
| `retrier` | 11 (RT-01 to RT-11) | 8 | 0 | whether a failed run runs again and after how long, in-process and across rounds rebuilt from result files |
| `route_table` | 8 (RT-01 to RT-08) | 6 | 0 | which providers serve a model, tool or agent name, and in what order (read at every call) |
| `run_selector` | 10 (RS-01 to RS-10) | 9 | 0 | which planned runs a pipeline runs next, from the pool the host hands over and the scores of the scenarios |
| `sandbox_policy` | 8 (SB-01 to SB-08) | 5 | 0 | a sandbox policy file of one format, read as what a sandbox here can enforce |
| `scenario_generator` | 10 (SG-01 to SG-10) | 9 | 0 | the runs an experiment plans, which every result row, resume and retry is keyed by |
| `scheduler` | 9 (SC-01 to SC-09) | 8 | 0 | the order an experiment's planned runs are started in, and so which runs a resumed experiment runs |
| `secret_generator` | 7 (GE-01 to GE-07) | 6 | 0 | the value of a secret that mas-ctl writes into the file store when it is missing |
| `secret_store` | 13 (SS-01 to SS-13) | 12 | 0 | the values behind the secret refs of a manifest |
| `send_api` | 12 (SN-01 to SN-12) | 9 | 0 | the tools an agent is given to send and delegate to other agents, restricted to the peers and groups it may reach |
| `service` | 8 (SP-01 to SP-08) | 8 | 0 | one kind of service the ctl service engine runs (a process, a compose project), started, probed and stopped |
| `sink_dispatcher` | 5 (OB-18 to OB-22) | 5 | 0 | how the operator hands each transition to the observability sinks of a run, one bounded queue and one worker per sink |
| `skill_catalog` | 10 (KC-01 to KC-10) | 10 | 0 | the list of skills the model is told it may activate (name and when-to-use only) |
| `skill_impl` | 17 (KI-01 to KI-17) | 11 | 0 | the engine that finds, activates, reads and runs the skills |
| `skill_shell` | 13 (KS-01 to KS-13) | 9 | 0 | the tool that runs a script or a command launcher of a skill |
| `skill_tools` | 12 (KT-01 to KT-12) | 9 | 0 | the tools the model uses to activate a skill and read its files |
| `step` | 15 (ST-01 to ST-15) | 15 | 0 | one stage of an experiment pipeline, built from a name and a config |
| `summarizer` | 13 (SM-01 to SM-13) | 12 | 0 | the older turns of a history, compressed into text or dropped |
| `system_plugin` | 13 (SP-01 to SP-13) | 10 | 0 | the tools the kernel runs for the agent (timer, inbox, human question, sub-agents) |
| `team_source` | 7 (TS-01 to TS-07) | 4 | 0 | who is in a team, read by the team authorization provider at every decision |
| `timer` | 16 (TM-01 to TM-16) | 15 | 0 | the timers an agent arms to hear from itself later (a message to itself when one is due) |
| `tool_provider` | 20 (TP-01 to TP-20) | 16 | 0 | the tools an agent may call, advertised to the model and run by name |
| `topology` | 11 (TO-01 to TO-11) | 10 | 0 | which agents of a system may reach which, expanded from a named shape at deploy time |
| `transport_classifier` | 9 (TC-01 to TC-09) | 9 | 0 | the native transport events made from the SDK spans of a protocol |
| `turn_end` | 13 (TE-01 to TE-13) | 11 | 0 | the call a turn with no termination makes, and the bound of a request |
| `user_io_contract` | 10 (UI-01 to UI-10) | 9 | 0 | the progress updates shown to whoever watches a session |
| `webserver` | 11 (WS-01 to WS-11) | 8 | 0 | the server that serves an agent's ASGI application on a host and a port |
<!-- /contract-kinds -->

A sandbox of kind `execute_sandbox` may declare `runs_in_process = False` (a class attribute, `True` when absent) when it
runs the tool body in another process and gives results back by copy. Host memory is then out of reach, so the kit asks
the same three things through what does cross the boundary: XS-01 counts the runs on a pipe the body inherits, XS-02
compares the exception by type and arguments instead of identity, and XS-08 reads what the nested body saw from its return value.
A sandbox that declares it without running elsewhere is still held to the other invariants.

A sandbox is asked about the network, signals, reads and limits only when it declares them (`confines_network`,
`confines_processes`, `confines_reads` with `denied_reads`, `limits`), so a run of `confined` with no options skips XS-11 to XS-14 for the plain reason that it
promises nothing there. Give the options to see them held:

```bash
mas-ctl verify --plugin confined --params '{"timeout_s": 1, "deny_network": true, "deny_signals": true, "deny_read": ["/path/with/files"]}'   # 14/14 on macOS
```

`mas-ctl verify --plugin NAME` checks a registered plugin against every contract it implements (the kinds of the kit that
have a plugin of that name); `--kind K` narrows it, `--only ID` narrows to invariants. A plugin that is not registered
(`module:Class`, `file.py:Class`) needs `--kind`. `--plugin KIND TARGET` is the older form, for one contract, and the only
one that takes `--certify`.

### Limits of the kernel, and of the plugins that hold one

Two groups of production limits have checks of their own (see [Hardening for production](hardening.md#how-each-lever-is-checked)).
A plugin that holds a limit on a measured quantity (the `budget` plugin: tokens, cost, session time; `resource_limit`:
peak memory, CPU time) is held to GV-19 and GV-20 of the governance kit: it passes the calls within the limit, refuses
them with a reason once over and keeps refusing, still lets the answer to the client through, and does nothing when the
limit is not set. A plugin gives its limits to the kit as `Lever` rows (`GovernanceConformance.make_levers`); the kit
knows the two registered ones by name. The limits that belong to the kernel and not to a plugin (a tool's
`timeout_seconds`, `engine.timeout`, `traces.max_bytes`, the `sys_stats` record of a run's end) have no subject to
certify: `mas.testkit.contracts.kernel_limits` (KL-01 to KL-06) runs against the kernel itself, as a pytest mixin
(`KernelLimitsConformance`), and its tests replace each enforcement with a version that does not enforce to see the
invariant turn red.

Each kind has a pytest mixin (`<Kind>Conformance`) and runs from `mas-ctl verify --plugin KIND TARGET`. Every kit is
mutation-tested: each invariant has a deliberately broken plugin that must turn it red, and every registered plugin must
pass. There is no list of failures to tolerate: a plugin that breaks an invariant fails the certification, and the fix
goes in the same change that adds or tightens the invariant.

`verify` reads the agent spec, so it covers the plugins an agent names. The call pipeline sits in the infra, which it does
not read yet (a spec-level gap). Where a catalogue entry has a gap, `mas-ctl verify --complete` fails until it is closed.

## Machines as specs

The state machines the kernel relies on (the design pattern scheduler's phases, the activation slot, the timer inbox) are
written as specs in `mas/runtime/machines/specs/*.yaml` (schema `docs/schemas/runtime/machine.schema.yaml`): variables, inputs, guarded rules, what is visible, and the properties of the whole machine. The runtime runs a spec as it is written: each guard and update is compiled once into a closure, and a step is a lookup by input name, the guard checks and a new state tuple (`step(spec, state, input) -> (state, output)`); no Python is generated from a spec. A counter is a whole number with no upper bound; only the walk of the graph caps it. A coupling (`specs/couplings/*.yaml`) wires the output of one machine to the input of another. The kit `machine_conformance`
drives the real code through every input sequence up to a depth (de-duplicated by visible state) and checks that the
state and outputs equal the table's, that a forbidden input is refused and changes nothing, and that the real graph is
the table's graph. The same table is exported (JSON or a graph), so an external tool reads what the code is checked against, not
something written apart from it:

```bash
python -m mas.testkit.validate export-machine activation --format json   # also: dot
python -m mas.testkit.validate check-graph graph.json --machine activation  # an external state graph against the table
python -m mas.testkit.validate check-machine machine.yaml                    # a machine a plugin ships: well formed, total, keeps its properties
python -m mas.testkit.machines.docs --write                                  # rewrite the tables of the design documents from the specs
python -m mas.testkit.machines.bench                                         # the cost of a step and of a turn, engine against hand-written
```

A plugin ships its machine as `<module>.machine.yaml` next to its module (or `machine.yaml` in a package). `mas-ctl verify` and `check-machine` refuse a machine that has no rule, or two, for an input in a state it is fed in, that leaves its variables' domains, or that breaks a property it declares. A flavour or a MAS composes machines by name in a coupling file; an entry ending in `.yaml` is read from beside the coupling.

A machine file also says how the machine plugs in, so adding a machine edits no runtime file: `external` (who feeds each input no link drives: a plugin API, or a host-only source such as the clock; an input has one source), `links` (the syncs it takes part in, written in its own file) and `brought_by` (the plugin kinds whose wiring brings it). A link is a sync: the output side owns the transition and the input side joins it, so what a machine needs is derived from its links (nothing is written), and a link that closes a loop is marked `feedback: true`. `mas-ctl verify` assembles the coupling of the agent from the machines of its wired plugins and checks it as it checks the library's own: ports exist, no input is left undriven or driven twice, every machine a link names is in the coupling, a loop has its feedback marked and a feedback closes a loop. Example: a journal plugin ships `journal.machine.yaml` with a link `dp_scheduler.answer -> journal.result` and `brought_by: [journal_writer]`; nothing under `mas/runtime` names it. A policy or a workflow is a machine too. It joins a transition the scheduler offers as a veto: `links: [{from: dp_scheduler.call, to: refund.refund_big, role: veto, answers: [allow, hold, block]}]`. The scheduler offers `call` before a call leaves, `result` before a result reaches the model and `resolved` when a human answered a hold (`offers` in `dp_scheduler.yaml`); the strictest answer wins (`allow` < `hold` < `block` < `end`), so a table can only make the agent stricter. An input says which events it is with `when` (`tool == 'refund' and args.amount > 100`), the one place a value is read: the table sees only the symbol, so what the model says about approval changes nothing. The kernel runs them through its governance chain: `RuntimeKernel.add_policy(table)` adds a plugin that offers each call to the tables (`allow` is ALLOW, `hold` is a human hold, `block` is BLOCK, `end` is TERMINATE), a human's allow of a held call is offered on `dp_scheduler.resolved`, and the name and success of each tool result on `dp_scheduler.result` (so a workflow table advances; its answer there is not used yet); the profile and plugins the config already has still run, and the strictest verdict wins. Two runnable examples, with the properties the kit proves on them, are in `docs/examples/policies/` (a refund above 100 needs a manager's yes; tool B only after tool A). State can travel between agents (opt-in: a spec whose tables declare no `carries` is verified, run and checkpointed exactly as before): a table says what it `carries` (a number up to a `max`, or one of some `values`), the input that sends it and the input that takes it, and the message holds it in a `carried` bag that only the sending host sets. `mas-ctl verify` refuses an edge of the team whose link does not claim `carries`, whose peer has no table that takes a field, or whose type cannot hold it; a send with carried state on a link that does not claim it is refused at send time, never sent without it. Carried state is negotiated and signed before it is delivered: the link offers the names, the receiver accepts the ones its tables take, and a packet that is unsigned (off a trusted channel), replayed, expired, for another recipient, from an identity other than the signer, or holding a name no table owns is refused with a typed code. The kit (`mas.testkit.contracts.carried_state`, CS-1 to CS-9) checks this on any pair of halves, protocol-free. Naming: `mas-ctl validate` checks the schema of a spec, `mas-ctl verify` is the one contract and proof command, `mas-testkit validate <kind> <plugin>` runs the kit of one plugin. At team level the edge is declared in the sending agent's `communication.peers` (`link`, `signing`) and `mas-ctl verify` shows, per edge, CS-2 (the link claims `carries` and `negotiate`), CS-4 (a hop that leaves the process is signed with a named key, or carries only what the receiving table treats as `unverified`), CS-6 (every carried name has an owner on the far side) and CS-7 (every table on the edge has a conservation property the kit proves, so the team's total is conserved with what is in flight); the contract's own CS-1 to CS-9 are proved with `--run`, and the limits are listed with `--verbose`. The key an edge names is a reference: at run time an optional `KeyStore` resolves it to the signer (`Sender.for_edge(agent, signing, store)`; a key that does not resolve refuses the send with `carried.key_missing` before anything leaves, and names the reference, never key material). It is off by default: with no store `verify` checks the key is named and lists that limit, and given one (`verify(keys=store)`) it also fails an edge whose key the store does not hold. The deployment brings the store; the kit has an in-process one for tests. `docs/examples/budget/` is a planner that hands a slice of a budget to a researcher; the conservation property says no token is created or lost. A counter is a table too: a `conservation` property (`parts: [live, stopped]`, `total: spawned`) says that what is held and what is spent always add up to what was granted, and the kit checks it on every reachable state. The `lock` table (free or held, never two holders) ships with the library; a link with `role: pool` draws on a counter whose owner states such a property. An offered transition lists the answers it takes (`offers: {call: {answers: [allow, block]}}`) and a table that answers more is refused. A rule can also name shared code by name (`do: [write]`, an *effect*, registered with a contract and a closed set of answers); each answer is fed back to the table as an input (`from: write, answer: acked`) in the same step.

A customer's policy or workflow document can be the source of such tables. A `policy_importer` plugin (`odrl` reads a subset of ODRL, `bpmn` a subset of BPMN's element names, as a mapping or as BPMN XML) compiles the document to `machine/v1` tables; it is an untrusted generator, so what it writes is read by the same loader and held to the same checks as a hand-written file, and `mas-ctl verify --plugin policy_importer odrl` certifies it (PI-01 to PI-10: well formed and total tables, properties that restate every input in words and hold on every reachable state, only vetoes, the answers of the importer's own cases, a construct it does not understand refused by name). What the importers read, what they refuse and their limits are in [Policy and workflow import](policy-import.md); the worked example is `docs/examples/refund_documents/`.

A policy that speaks of the whole team (who may delegate or send to whom, the budget slice of each delegation, ordered and approved steps) is compiled, once, by a `policy_compiler` plugin (`team`, `mas-ctl compile POLICY [--out DIR] [--check]`) into the tables, `carries:` and `communication.peers` of every agent. The compiler is certified the same way (`mas-ctl verify --plugin policy_compiler team`, PC-01 to PC-10): the team it writes must pass the checks of `--mas` (WM-1 to WM-4) and its tables are driven with the policy's own facts (each slice handed on and taken, each step after the steps it follows, each approval). See [Team policy compilation](policy-compile.md).

## Every plugin, on every change

`.github/workflows/plugin-certificates.yml` runs `task certify-all` when plugin, runtime, library or testkit code
changes. A push to main, a release tag and a manual run certify every registered plugin of every kind with its default
params. A pull request certifies only the plugins its changed files can affect (`task certify-all CHANGED=file`, where
the file lists one changed path per line): a plugin is certified again when a file its certificate hashes changed (its own
source, the kernel code its contract runs, the kit's checks), when its kind's `contracts.d` entry
changed, when a file of the testkit that belongs to no single kind changed (its machinery, the catalogue, the mocks'
data, `contracts/base.py`), or when a contract, mock or machine this kind imports, directly or through another
module, changed (`identity_invariants.py` reaches every identity scheme); the others are reported as skipped. A pull
request that also changes code outside the testkit (the runtime, `ctl/`, a library or a lab component: a certificate hashes only
the plugin's folder and the kernel code its contract runs, not the helpers a plugin uses) certifies every plugin. The
fingerprint of a certificate hashes the same files, so a certificate goes stale exactly when `certify-all` would run it again. The run fails on a plugin that
breaks an invariant, and on a plugin the kit cannot build (`--allow-uncertifiable` is for a machine without the optional
libraries; CI never passes it). `JOBS=n` certifies n kinds at once, each kind in a process of its own, and `task certify-all`
fails when it certifies nothing outside a `CHANGED` run, when a `--kind` names no kind the kit covers, when `JOBS` is below one, and
for a kind whose process raised, died or ran over its time limit (that kind is named, the others keep their results). `task certify-all OUT=dir`
keeps the certificates; a release ships them in the `mas-ctl` package (`mas/ctl/certificates/`), where `verify` and
`mas-ctl plugin certificates` read them next to the ones kept locally. A shipped certificate is trusted like a local one:
only while the plugin source, the kernel code it exercises, the kit's checks and the params still hash to what it holds.

A plugin is compliant or it is not: there is no grade for a plugin. Its certificate holds only the invariants of its
contract, the ones every plugin of its kind must hold plus those of the optional features it declares (a plugin that
arms no timer has no timer invariant). `certify-all` fails on a violated invariant, on an invariant of the contract
that did not run (the kit could not build what it needs), and on a plugin the kit cannot build. The run writes a job
summary (`task certify-all REPORT=file` keeps the JSON it is made from) that lists them; `JOBS=n` certifies n kinds at
once. Grades are for a spec: `mas-ctl verify` on an agent or MAS.

`certify-all` also fails on an invariant that no registered plugin of its kind runs (it is skipped, or outside the
contract, on every one): such a check could never turn a broken plugin red. It is judged only for a kind whose plugins
were all certified in that run, and `--no-vacuity` switches it off for a partial local run (CI never does). The shipped
plugins do not declare every optional feature, so the kit brings reference plugins (`mas.testkit.reference`, listed as
`references:` in the catalogue, certified after the registered ones): a retrier with `max_attempts` and `backoff_s`, an
executor with a `timeout_s`, a tool provider that claims its tools, two design patterns (one arms timers, one bounds its
rounds), a sandbox that confines the network, processes, limits and paths (the OS-backed `confined` one where the machine has a
backend for every option, the portable jail otherwise; `certify-all` prints a `NOTE` line saying which ran), and four identity schemes (a wallet that
delegates, handshakes, verifies, describes and revokes; one that derives from a parent's evidence; one that signs; a
verifier with an advisory challenge). They are small, hold every invariant of their contract, and are not shipped to users. A reference only shows an
invariant can run, so `mas.testkit.declared` also fails a shipped identity scheme, retrier or executor whose class does
not declare a feature its code keeps, or declares one it does not support (none today).

### The testkit's own tests

The kits are themselves tested: each one must turn its deliberately broken plugins red (`testkit/tests`,
`task verify-testkit`; `TESTS='paths'` runs only those files, `XDIST='-n 4'` sets the processes). That the registered
plugins hold their invariants is not tested a second time here: `task certify-all` (the `Certify plugins` job) checks every registered plugin against every invariant of its contract and fails on a violation, on a plugin the kit
cannot build and on a kind with no registered plugin. The kit tests keep only what it does not run: a registered plugin
under another configuration (a ceiling, a real inbox, a composed state machine) and the variants of a kit. The
`Testkit tests` job of the same workflow runs them beside the certification, not after it, and chooses what to run with
`scripts/ci_testkit_tests.py`:

| What changed | What runs |
| --- | --- |
| push to main, a release tag, a manual run | every kit test |
| the testkit's machinery or shared data, a shared test helper, `runtime/`, `ctl/` outside its `src/`, packaging (`pyproject.toml`, `uv.lock`, `Taskfile.yml`), `.github/actions/`, the selection scripts or the workflow, the source of a library, the `pyproject.toml` of a library or lab component | every kit test |
| the source of `ctl/` or of a lab component (`mas.ctl`, `mas.lab`) | the tests that import a `mas.ctl` or `mas.lab` module, directly or through the modules they import (the testkit's, the libraries' and the tests' own; a module loaded by name through the plugin registry is not followed). |
| a contract, mock or machine of the testkit | the tests that name its kit, and those of every kit whose contract imports it, directly or not (a shared helper such as `contracts/base.py` reaches them all) |
| a `contracts.d` entry | the tests that name its kit |
| a kit test file | that file |
| anything else (docs, other tests) | none |

A deleted file counts as a change. The paths that start the workflow are the ones the selector reacts to; a test keeps
the two lists equal. A test file that skips on a missing library is an error, not a skipped file, and no kit test may
mark an expected failure or keep a table of tolerated findings: a plugin that breaks an invariant makes a test red.


## What the report shows

By default `verify` prints violations, plugins not known to hold, any `--require` that failed, and one line of totals.
Most guarantees are routine, so they are listed only with `-v`. `--require NAME` (a property id, `kind.id` or a
class such as `security`) fails unless that guarantee holds in every plugin of the spec that carries it, and also when
nothing in the spec carries it.

A violated property is shown with its severity, class and tier, the invariant ids that failed and its statement,
most severe first, then a line of totals by severity and class. `--details` adds the message of each failed invariant.
The certificate keeps verdicts, not traces, so `--trace` names the command that prints them for that plugin:
`mas-ctl verify --plugin KIND NAME --trace`.

## The report of a check

`mas-ctl verify --plugin KIND TARGET` (and `--certify`) check one plugin and print a report, not a list of invariants:

```bash
mas-ctl verify --plugin skill_tools my_pkg:MyTools             # the short report
mas-ctl verify --plugin skill_tools my_pkg:MyTools --details   # every invariant's message, skipped ones with the reason
mas-ctl verify --plugin skill_tools my_pkg:MyTools --trace     # the failing trace of each violation
mas-ctl verify --plugin design_pattern react --trace-dir out/  # the traces, and each scenario's run in out/ as JSON
mas-ctl verify --plugin skill_tools my_pkg:MyTools --json      # the same data, for a tool
```

The short report has:

- the rating: grade, score and coverage (see Rating), and what capped the grade;
- the properties by severity (high, medium, low), by class and by tier, each with its score and how many are
  guaranteed, violated, not checked or gaps;
- each violated property, most severe first: `[severity] class/tier  property  (invariant ids)  plugin: kind name`, and
  its one-line statement;
- when something failed, the line `re-run with --trace for the failing trace`.

`--details` shows the message of each failed invariant and the list of every invariant with its verdict. `--trace`
shows, for each failed invariant, the frames of the check and the message that stopped it (the counter-example).
Messages and traces are cut for the terminal; `--json` has them whole. The JSON carries the same data as the text:
`rating`, `violations` (each with `property`, `severity`, `class`, `tier`, `statement`, `plugin` and the failed
`invariants` with their id, statement, verdict and message), every invariant, and, with `--trace`, the traces. A
failure that no catalogue property carries is listed on its own. The exit code is 1 when an invariant fails.

A gap says why nothing checks it, by kind: `open` (could be checked, not yet), `elsewhere` (owned by the kernel or the
host and checked there), `needs_live` (needs a network, a live service or a real wait), `plugin_specific` (the meaning
depends on the plugin), `bounded` (a bound of the check itself, such as the depth of a machine replay) and
`not_applicable` (no plugin can exercise it today).
