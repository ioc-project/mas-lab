# Executors and the wire

The kernel decides; it does no effect. Everything a run does to the world is a **command** the kernel gives and an
**answer** that comes back as a message, and the code in between is an **executor**. The loop that moves them
(`runtime/src/mas/runtime/driver/loop.py`) knows no model, no tool and no person: it takes a message, asks the machine
(the kernel, carried by its tables) for the commands, sends each command to the executor of its kind, and puts the answers
back on the queue, until nothing is left to do or the step budget is spent.

```text
message -> taps(before) -> machine.step -> commands -> taps(after) -> executor(kind) -> answers -> message ...
```

A command and an answer are immutable values. Their bytes are canonical JSON (`mas.runtime.machines.wire`): keys sorted, no
space, no `NaN`, no integer beyond 2^53, so a recorded run is readable, comparable byte for byte, and replays with no
executor at all. The kind of a command is its class name followed by its `op` when it has one (`InvokeEngineIo.TOOL_CALL`).

## The catalog

<!-- wire-catalog -->
The commands of the kernel, by kind, and the executor that serves each (a field marked `?` has a default). Written from `mas/runtime/schema/egress.py` (do not edit it here: change the model and run `python -m mas.testkit.machines.docs --write`).

| Command | Served by | Fields |
|---|---|---|
| `InvokeEngineIo.LLM_CALL` | `E-MODEL` | `correlation_id`: integer, `op`: LLM_CALL\|TOOL_CALL\|MEMORY_OP\|TRANSPORT_MSG, `destructive`?: boolean, `call_id`?: string, `parent_call_id`?: string |
| `InvokeEngineIo.TOOL_CALL` | `E-TOOL` | `correlation_id`: integer, `op`: LLM_CALL\|TOOL_CALL\|MEMORY_OP\|TRANSPORT_MSG, `destructive`?: boolean, `call_id`?: string, `parent_call_id`?: string |
| `InvokeEngineIo.MEMORY_OP` | `E-MEM` | `correlation_id`: integer, `op`: LLM_CALL\|TOOL_CALL\|MEMORY_OP\|TRANSPORT_MSG, `destructive`?: boolean, `call_id`?: string, `parent_call_id`?: string |
| `InvokeEngineIo.TRANSPORT_MSG` | `E-NET` | `correlation_id`: integer, `op`: LLM_CALL\|TOOL_CALL\|MEMORY_OP\|TRANSPORT_MSG, `destructive`?: boolean, `call_id`?: string, `parent_call_id`?: string |
| `EmitClientResponse` | `E-REPLY` | `content`?: string, `finish_reason`?: stop\|error\|cancelled, `artifacts`?: list of object, `task_state`?: working\|completed\|input_required or null, `stream_chunks`?: list of string, `failure_class`?: string |
| `EmitHitlRequest` | `E-HUMAN` | `request_id`: integer, `question_type`?: HitlQuestionType, `question`?: string, `choices`?: list of string, `pending_schedule`?: NONE\|LLM_CALL\|TOOL_CALL\|MEMORY_OP\|TRANSPORT_MSG, `offered_actions`?: list of HitlResolveChoice, `context_data`?: object |
| `RaiseBoundaryError` | `E-REPLY` | `code`: string, `recoverable`?: boolean, `message`?: string, `policy_name`?: string |
| `RequestCtxAssembly` | `E-CTX` | `collect_id`?: string, `operator_context`?: string |
| `NoOp` | nobody (asks nothing) |  |

The answers, and the executors that may give each:

| Answer | Given by | Fields |
|---|---|---|
| `UserInputReceived` | `E-MODEL`, `E-TOOL`, `E-MEM`, `E-NET` | `user_turn_id`: string, `text`: string, `content`?: string or list of object or null, `task_id`?: string, `session_id`?: string, `upstream_correlation_id`?: integer or null, `source`?: string, `sender`?: string, `intent`?: string, `message_id`?: string |
| `LifecyclePause` | the outside of the driver | `reason`?: string |
| `LifecycleResume` | the outside of the driver |  |
| `LifecycleAbort` | the outside of the driver | `reason`?: string |
| `EngineIoReturn` | `E-MODEL`, `E-TOOL`, `E-MEM`, `E-NET` | `correlation_id`: integer, `response_kind`?: MODEL_TEXT\|TOOL_RESULT\|TRANSPORT_ACK\|ERROR, `next_step`?: STOP\|TOOL_CALL\|PARALLEL_TOOL_CALLS\|LLM_CALL\|DELEGATE, `tool_name`?: string, `tool_arguments`?: object, `parallel_tools`?: list of ToolCallSpec, `text`?: string, `usage`?: object, `finish_reason`?: string, `provider_state`?: object, `offered_tools`?: list of string or null, `failure_class`?: string, `failure_code`?: string, `retry_attempts`?: integer, `queue_wait_ms`?: number or null, `tool_fingerprint`?: string, `exec_ms`?: number or null, `max_tokens`?: integer or null, `truncation_retries`?: integer, `cache_status`?: hit\|miss or null, `cache_layer`?: string, `cache_events`?: list of object, `pricing`?: object |
| `CtxAssemblyComplete` | `E-CTX` | `collect_id`?: string |
| `HitlApprove` | the outside of the driver |  |
| `HitlResolve` | `E-HUMAN` | `request_id`: integer, `resolution`: HitlResolveChoice, `answer`?: any or null, `operator_context`?: object |
| `OperatorSteerReceived` | `E-MODEL`, `E-TOOL`, `E-MEM`, `E-NET` | `steer_id`?: string, `context_text`?: string, `source`?: string, `sender`?: string, `intent`?: string |
<!-- /wire-catalog -->

## The executors

An executor declares the kinds it serves and the types of answer it may give. The loop refuses a table where a kind the
kernel can give has no executor or two, and an answer outside the declared set (`UndeclaredAnswer`). An executor reads the
world and writes only what it owns; a command is never changed (`mas.testkit.contracts.command_executor`, kit `CX-01` to
`CX-07`, run on every executor below with a reference executor and a mutant for each invariant).

<!-- executor-table -->
The executors the loop runs, written from `mas/runtime/driver/executors` (do not edit it here).

| Executor | Serves | Answers | Runs | Module |
|---|---|---|---|---|
| `E-MODEL` | `InvokeEngineIo.LLM_CALL` | `EngineIoReturn`, `OperatorSteerReceived`, `UserInputReceived` | with the others of its step | `executors.calls` |
| `E-TOOL` | `InvokeEngineIo.TOOL_CALL` | `EngineIoReturn`, `OperatorSteerReceived`, `UserInputReceived` | with the others of its step | `executors.calls` |
| `E-MEM` | `InvokeEngineIo.MEMORY_OP` | `EngineIoReturn`, `OperatorSteerReceived`, `UserInputReceived` | with the others of its step | `executors.calls` |
| `E-NET` | `InvokeEngineIo.TRANSPORT_MSG` | `EngineIoReturn`, `OperatorSteerReceived`, `UserInputReceived` | with the others of its step | `executors.calls` |
| `E-HUMAN` | `EmitHitlRequest` | `HitlResolve` | one command at a time | `executors.edge` |
| `E-CTX` | `RequestCtxAssembly` | `CtxAssemblyComplete` | one command at a time | `executors.context` |
| `E-REPLY` | `EmitClientResponse`, `RaiseBoundaryError` | none | one command at a time | `executors.edge` |

The observers, in the order they run before and after each step:

| Observer | Module |
|---|---|
| `E-CTX` | `executors.context.Bind` |
| `E-CTX` | `executors.context.Transcript` |
| `E-GOV` | `executors.gov.Gov` |
| `E-OBS` | `executors.obs.Obs` |
<!-- /executor-table -->

`E-ACCT` (usage accounting) is asked through the kernel's own bus; `E-JOURNAL` and `E-CKPT` write the journal and the
checkpoint outside the driver; `E-SPAWN` is a tool of the engine. They are named in the plan and are not executors of this loop yet.

`E-CLOCK` is the only reader of time and of fresh ids: `stamp`, `fresh_id`, `monotonic`, `sleep`, `asleep` and `jitter`; the
retry and slot-wait tables wait through it.

The machines that name a command, the executor that serves it, the facts they say and the claims they keep, written from
`mas/runtime/machines/catalog.py` (also `python -m mas.runtime.machines.catalog`):

<!-- machine-catalog -->
| machine | commands (executor) | says | claims |
|---|---|---|---|
| `activation` | none | 6 | 1 |
| `checkpoint` | none | 8 | 5 |
| `children` | none | 5 | 1 |
| `dp_batch` | none | 5 | 4 |
| `dp_batch_retry` | none | 3 | 3 |
| `dp_laws` | none | 9 | 7 |
| `dp_scheduler` | none | 12 | 5 |
| `forward_hops` | none | 2 | 2 |
| `host_admit` | none | 16 | 5 |
| `host_flow` | none | 9 | 5 |
| `host_life` | none | 7 | 3 |
| `host_serve` | `host.deliver` (E-HOST), `host.ends` (E-HOST), `host.refuse` (E-HOST), `host.release` (E-HOST), `host.render` (E-HOST), `host.run` (E-HOST), `host.take` (E-HOST), `host.wake` (E-HOST), `host.wakes` (E-HOST) | 12 | 6 |
| `lock` | none | 4 | 3 |
| `resend` | none | 5 | 4 |
| `secret_cache` | none | 5 | 5 |
| `secret_egress` | none | 4 | 4 |
| `session_status` | none | 9 | 4 |
| `spec_delta` | none | 5 | 2 |
| `steer_route` | none | 9 | 4 |
| `timer_inbox` | none | 6 | 1 |
| `transport_filter` | none | 3 | 5 |
| `turn_close` | none | 9 | 4 |
| `turn_guard` | none | 7 | 6 |
| `turn_outcome` | none | 7 | 3 |
| `turn_send` | none | 5 | 3 |
| `wallet` | none | 5 | 1 |
| `a2a_handshake` | `a2a.send_reply` (E-A2A) | 9 | 4 |
| `a2a_task` | none | 9 | 5 |
| `mcp_retry` | none | 2 | 2 |
| `mcp_session` | none | 7 | 5 |
| `mcp_setup_breaker` | none | 4 | 4 |
| `mcp_task` | `mcp.cancel_runner` (E-MCP), `mcp.run_tool` (E-MCP) | 12 | 5 |
| `slim_link` | `slim.close_connection` (E-SLIM) | 6 | 5 |
| `stack_lifecycle` | `stack.start_layers` (E-STACK), `stack.stop_layers` (E-STACK) | 5 | 4 |
<!-- /machine-catalog -->

## What may touch the world

A module that decides must give the same answer to the same message on any host and on any day. Each module of the runtime is
scanned for the primitives that break that (sockets, processes and threads, a clock or a sleep, random numbers and fresh ids,
files, the environment, an `await`), and `runtime/tests/io_allowlist.yaml` says which module may use which family. A new use
in a module not listed fails the test, and so does a listing nobody uses any more; a module of the *zone* (`kernel`,
`machines`, `schema`, the loop) is listed only with a reason. Run `python -m mas.testkit.machines.determinism` to check it and
`--write` to rewrite the families after a review.
