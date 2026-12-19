<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Plugin APIs: a plugin uses only what it declared

A plugin never touches a state machine. It calls an API the host gives it; the API sends one input to the machine; the machine moves the state. The host builds each API from what the plugin declared, once, when it wires the plugin. An API the plugin did not declare is not there: the call is refused, an `api_refused` event goes in the trace, and the machine never sees an input.

## Why

A flag such as `ARMS_TIMERS` on a plugin class used to be a note to the reader: no runtime code read it, so a plugin that said it did something it did not do (or did what it never said) was caught only by its own good behaviour. Some kinds were found by guessing a method name. Declaring and being allowed were two different things. Now one declaration decides what the host wires.

## Groups and APIs

APIs come in two levels. A *group* holds *APIs* (`timers.arm`). A plugin declares a whole group or single APIs of it, in one place:

```python
class SubagentSpawner:
    USES = frozenset({"children"})            # the group
    # USES = frozenset({"children.spawn"})    # or one API
```

The vocabulary is closed: a name outside it, or an API of a group that the plugin's kind may not declare, is an error at registration (`mas.runtime.boundary.apis`, the `GROUPS` table). `mas-ctl verify` and the test kit read the same table.

| Group | APIs | Drives (machine input) | Kinds that may declare it |
|---|---|---|---|
| `timers` | `arm`, `cancel`, `list` | `timer_inbox.arm_*`, `timer_inbox.cancel_*`, `host_flow.arm`, `host_flow.cancel` | system plugin, design pattern, engine tool, tool provider |
| `inbox` | `enqueue`, `wake`, `refuse` | the receive API's own queue and turn start | receive API |
| `delegation` | `send`, `send_wait`, `answer`, `sender`, `headers`, `group` | `activation.delegate`, `activation.answer` | send API, agent comm, engine tool |
| `model` | `call` | `dp_scheduler.llm_*` | summarizer, design pattern, assembler |
| `tools` | `call` | `dp_scheduler.tool_*`, the batch results | design pattern, tool provider, engine tool |
| `steer` | `interrupt`, `redirect` | `dp_scheduler.steer`, `steer_mid` | design pattern |
| `hitl` | `ask`, `answer_by_itself` | a question to a person | HITL contract, governance |
| `children` | `spawn`, `run`, `stop` | the spawn ledger and the children alive | engine tool |
| `identity` | `describe`, `verify`, `sign`, `handshake`, `revoke`, `delegate`, `issue` | the wallet | identity scheme |
| `export` | `emit` | events leaving the process | observability |
| `process` | `start` | an operating-system process | agent loop |
| `state` | `save`, `restore` | a checkpoint | memory, checkpoint store |

Some inputs have no API at all. The host alone feeds them: the clock (`fire`, `stale`), the lifecycle (`pause`, `resume`, `abort`) and a person's answer (`hitl_allow`, `hitl_skip`, ...). No plugin kind can declare them, and the test kit checks every external input of a machine has exactly one owner, a plugin API or the host (`Coupling.api_problems`, written from `couplings/host.yaml`).

## The door of each group

Every API a plugin declares is the host's own bound function. The plugin has no other road to the machine.

| Group | The door | What the plugin gets |
|---|---|---|
| `timers` | `system_plugins/apis.py` | `context.apis.timers.arm / cancel / listing`; the host finds the inbox |
| `inbox` | `ReceiveHost._door` (`receive_host.py`) | `enqueue` and `refuse` decide a message's fate; an undeclared refusal is not honoured, the host serves the message itself, and `api_refused` is emitted. `wake` is read by the receive host |
| `delegation` | `SendTool._send_door`, `_link_door` | `send`, `send_wait`, `answer`, `headers`, `group` on the send API and the link. An undeclared `headers` or `group` is refused, never stripped. `sender` is the one exception: the host always names the agent as the sender and a2a never puts it on the wire, so a link that did not declare `sender` is handed an empty one |
| `model` | `boundary/model_doors.py` (summarizer), `boundary/pattern_gate.py` (design pattern) | a summarizer holds only `api.model.call`, no engine; the kernel gate undoes a step in which a pattern asks for the model undeclared |
| `tools` | `PatternGate` | the same gate, for the tool calls a pattern asks for |
| `steer` | `PatternGate` | a steer from idle needs `steer.interrupt`, one mid-turn needs `steer.redirect`; an undeclared steer is refused before the pattern sees it |
| `hitl` | `boundary/host_doors.py` | `ask` registers the question and waits; `answer_by_itself` returns and logs the answer |
| `children` | `ApiEngineToolContext` | `spawn`, `run`, `stop` over the spawn ledger |
| `identity` | `Caller` | an undeclared operation is replaced by a refuser; the refusal is still the typed `unsatisfiable` error callers read (`IdentityApiNotDeclared`) |
| `export` | `host_doors.export_session` | the HTTP session an exporter sends through; a sink that did not declare it opens no socket (kit socket guard) |
| `process` | `host_doors.start_process` | the only `Popen` of the host; the stdio loop starts its child through it |
| `state` | `state/registry.py`, `state/checkpoint_api.py` | memory and checkpoint stores save and restore only through these doors; a read-only store is refused |

Two things in the old vocabulary are not APIs, and are listed as host-only: the context an assembler or a context manager hands the turn (`dp_scheduler.ctx`, `ctx_blocked`) and a tool a provider serves (`tools.serve`). In both the host calls the plugin and uses what it returns; the plugin calls nothing, so there is nothing to gate. What a pattern or provider may do, ask for the model or a tool, is gated where it asks.

The sockets, processes and model clients that plugins used to own now go through the doors above (`export`, `process`, `model`). Library code that opens its own connection under a declared group (the A2A SDK client under `delegation`) is the group's door in the library's own code; the kit's socket guard checks that a plugin which did not declare it opens none.

## The refusal

`ApiNotDeclared(kind, plugin, api, why)` names three things and never a value: no argument, id or token. `why` is `not_declared`; `not_offered` is a declared API that a host wires no door for (a custom host; none of the library's plugins declares one). One event per refusal goes to the run's event stream:

```json
{"event": "api_refused", "kind": "engine_tool_provider", "plugin": "SubagentSpawner",
 "api": "children.stop", "reason": "not_declared", "agent_id": "p", "session_id": "s"}
```

The API object counts refusals (`api.refused`), so a refusal is counted even when nothing listens.

## Declaring is necessary, never sufficient

Declaring says "this plugin may ask". A Control or the governance chain can still refuse the call: tool and model calls keep going through the egress chokepoint, and the spawn ledger and depth ceilings keep applying after the gate. A Control can never grant an API the plugin did not declare. A Flavour may only narrow what a plugin declared, never widen it.

## Cost, and debug mode

The gate is passed once, at wiring. A declared API is the host's own bound function, so a call checks nothing. Measured (CPython 3.14, best of five, 2M calls; 500k for the kernel gate):

| Call | ns per call |
|---|---|
| the host function called directly | 18.6 |
| the API function bound once, then called | 18.4 |
| `api.children.spawn(...)` (two attribute reads, then the call) | 27.6 |
| a per-call set check, for comparison | 33.4 |
| debug mode (per-call checks on) | 90.9 |
| a refused call (event and exception) | about 540 |
| the kernel's gate on one model call of a design pattern | 90.4 |
| the same gate in debug mode | 141.4 |

The kernel's gate is a few tens of nanoseconds a step against model calls that take milliseconds or more.

Debug mode is off by default. `engine.api_debug: true` in the RuntimeEngine spec (or `apis.set_debug(True)` before an API is built; the old `MAS_API_DEBUG=1` works for one release with a warning) checks the declaration again on every call, and checks after each refusal that the state behind the API did not move. Use it in tests and when a host wires an API wrongly.

## Old flags

A class that still sets a flag (`STARTS_CHILDREN`, `wakes_on_enqueue`, ...) counts for one release as if it declared the matching APIs, and a warning says so once. A flag and a `USES` that disagree are an error. An identity scheme's `capabilities` is its declaration and needs no change.

## What this is not

It is not a sandbox. A plugin running in the same process can import a module and open a socket. The API guarantees that what the host offers refuses what was not declared; the test kit's socket and process guards catch a plugin that goes around it.

## How the kit proves it

For every API of its kind a plugin did not declare, the kit calls it and requires a typed `ApiNotDeclared` naming that API, one `api_refused` event with names only, and the machine behind it unchanged (the spawn ledger, the wallet, the inbox timers). It does this with the plugin's own declaration and with none, in normal and in debug mode. Invariants: `ET-14` (engine tools), `IS-58` (identity schemes), `TM-16` (timer), `SM-13` (summarizer), `DP-36` (design pattern), `AL-14` (agent loop), `OB-16` (observability), `HC-12` (HITL contract), `SN-12` (send API), `AC-18` (agent comm), `RC-15` (receive API), `ME-17` (memory), `CS-12` (checkpoint store). Their mutants are a gate that is not there, one that acts and then refuses, one that refuses silently, one that names the wrong API and an event that carries a value.

## The rows the machines cite

The test kit keeps a table (a state machine) for the state behind the `children` and `identity` APIs, and checks the real spawn ledger and the real wallet against it. Each rule of a table cites one of these rows by its name (`plugin-apis#<row>`), and a row that no table cites fails the kit, so this list and the tables stay together.

| Row | What the API does |
|---|---|
| `spawn-within-budget` | A spawn under the depth ceiling and the spawn-count ceiling makes one more child alive and counts one more spawn. |
| `spawn-over-budget` | A spawn once the session has spawned as many children as the ceiling allows is refused, and nothing moves. |
| `spawn-too-deep` | A spawn whose parent is already at the depth ceiling is refused, and nothing moves. |
| `run-a-live-child` | A turn on a live child is answered and changes no count. |
| `stop-a-live-child` | Stopping a live child releases it. The spawn count is a budget, so it is not given back. |
| `stop-an-unknown-child` | Stopping a child that is not alive is answered and changes nothing. |
| `delegate-a-live-identity` | A delegation derived from an identity that is not revoked adds one identity to the wallet. |
| `delegate-a-revoked-identity` | A delegation derived from a revoked identity is refused, and nothing moves. |
| `revoke-an-identity` | A revocation marks one more identity revoked, and the wallet keeps listing it. |
| `revoke-a-revoked-identity` | Revoking the identities again is answered and changes nothing. |
| `describe-a-live-identity` | A description of an identity that is not revoked is answered and changes nothing. |
| `describe-a-revoked-identity` | A description of a revoked identity is refused, and nothing moves. |
| `an-undeclared-operation` | An operation the scheme did not declare is refused by the wallet's door, and nothing moves. |
