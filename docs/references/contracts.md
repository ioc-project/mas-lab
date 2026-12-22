<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Contracts

A *contract* is a fixed interface between the kernel and the code it calls. The *kernel* is the core of `mas-runtime`. Read this page to learn which boundaries exist before you write a plugin. Other terms are in the [glossary](../glossary.md).

## The problem

The kernel must call tools, models, memory, and governance without knowing their implementations. A contract names what the kernel may call. A *plugin* implements one or more contracts. You swap a plugin without touching the kernel.

Example: a manifest picks a design pattern by name. The kernel calls it through the `DesignPatternPlugin` contract.

```yaml
spec:
  design_pattern: react
```

The kinds of contract, the Python interface of each and what each guarantees are in the testkit catalogue ([Verify](verify.md#contracts-the-kit-has)).

---

## Implemented in this release (OSS)

These boundaries are wired in the kernel. Tutorials and paper labs exercise them.

<!-- contract-table -->
| Kind | Interface | What it protects |
|---|---|---|
| `admission` | `mas.lab.benchmark.execution.roles.Admission` | when a run of an experiment may start, so that the runs in flight stay within what the endpoint accepts |
| `agent_comm` | `mas.runtime.contracts.agent_comm.AgentCommContract` | the link an agent uses to send a message to another agent and get its answer |
| `agent_directory` | `mas.ctl.directory.AgentDirectory` | a registry mas-ctl lists agent records in (search, publish and withdraw a record) |
| `agent_expose` | `library_ioa.plugins.a2a.exposure.A2AExposure` | the face an agent shows to its callers, an application that serves its card and takes its messages |
| `agent_loop` | `mas.runtime.contracts.agent_loop.AgentLoop` | the seam between a task a host hands over and the loop that runs it (the kernel, or an external harness) |
| `analyzer` | `mas.lab.benchmark.execution.roles.Analyzer` | the report on a merged results tree, produced after the runs by any process that has the tree |
| `artifact` | `mas.lab.lab.config.artifact_types.ArtifactType` | a thing a run leaves behind, with its place, its format and its live stream |
| `assembler` | `mas.library.standard.plugins.context.assembler.ContextAssemblerPlugin` | the prompt an agent sends to its model, assembled from the history, the memory and the skills within the token budget |
| `authorizer` | `mas.library.standard.lib.authorize.Authorizer` | who may talk to an agent once the identity scheme has verified who they are |
| `call_layer` | `mas.runtime.layers.base.LayerBase` | the next call of the pipeline (model call, tool call), wrapped |
| `checkpoint_store` | `mas.runtime.session.state.CheckpointStore` | the snapshots a session can be restored or backtracked to |
| `codec` | `mas.lab.benchmark.codecs.base.Codec` | the artifacts (events, traces) a pipeline writes to and reads from a store |
| `comm_pattern` | `mas.library.standard.lib.comm_pattern.CommPattern` | who a send goes to (the members of a group) |
| `command_executor` | `mas.runtime.driver.loop.Executor` | the code that serves a command the kernel gives and answers it as messages |
| `context_host` | `mas.runtime.contracts.context_host.ContextHost` | the transcript, the working memory and the archive of one agent, held for the driver and saved by the session as a value |
| `context_manager` | `mas.runtime.contracts.context_manager_contract.ContextManagerContract` | the conversation history the model is shown |
| `control_protocol` | `mas.runtime.contracts.control.ControlContract` | the wire on which an outside client drives a running agent system through its control object |
| `design_pattern` | `mas.runtime.machines.design_pattern.protocol.DesignPatternPlugin` | the agent's control loop, which decides what to ask next |
| `engine` | `mas.runtime.contracts.engine.EngineContract` | what runs the model and tool calls the kernel asks for |
| `engine_tool_provider` | `mas.runtime.contracts.engine_tools.EngineToolContract` | the tools that run another agent (delegate to a peer, spawn a child), and the children they start |
| `eval_metric` | `mas.library.eval.metrics.EvalMetric` | the score of one run, written next to the other metrics of an evaluation |
| `execute_sandbox` | `mas.runtime.contracts.sandbox.ExecuteSandbox` | the host's directory and environment while a tool body runs after governance said ALLOW |
| `executor` | `mas.lab.benchmark.execution.roles.Executor` | one attempt at a run, its deadline, and the verdict the retrier and the result file are built from |
| `framing_layer` | `mas.library.standard.lib.stack.layer.Layer` | the frame a protocol puts round the text of a message above the identity layer, written on send and read on receive |
| `governance` | `mas.runtime.contracts.governance.GovernancePlugin` | what is allowed, judged at every call and every engine return |
| `governance_judge` | `mas.runtime.contracts.governance_judge.GovernanceJudge` | the one door to governance that the kernel asks about a call, a return, an approval and a ceiling |
| `hitl_contract` | `mas.runtime.contracts.user_communication_contract.HITLContract` | the question a tool asks a human and the answer that resumes the agent |
| `hitl_responder` | `mas.runtime.contracts.hitl_responder.HitlResponder` | the answer to a question the kernel asked a human |
| `identity_scheme` | `mas.library.standard.lib.identity.contract.IdentityScheme` | the identity an agent presents, verifies and delegates (wallet, verifier, evidence) |
| `library_catalog` | `mas.runtime.contracts.library_catalog.LibraryCatalog` | which apps, datasets and tools the manifest libraries hold and where each one is, read when a library reference is resolved |
| `lifecycle_hook` | `mas.ctl.hooks.LifecycleHook` | what mas-ctl calls when an exposure or a run opens or closes (a record, a route), built from a row of the infra |
| `llm_provider` | `mas.runtime.contracts.llm_provider.LLMProvider` | the model a turn asks, an answer to a conversation in the shape the engine reads |
| `machine_conformance` | `mas.runtime.machines.spec.Machine` | the Mealy machines of MAS Lab (the scheduler phases, a parallel batch of tool calls, the activation slot, the timer inbox, the host flow that couples a timer, the inbox queue and the slot, the children an agent spawns, and the wallet behind the identity API) as specs (YAML, schema machine/v1) that the runtime runs as they are written and the code is checked against |
| `memory` | `mas.runtime.contracts.memory_contract.MemoryContract` | what an agent remembers between turns and sessions (episodic, semantic, procedural) |
| `model_catalog` | `mas.runtime.contracts.model_catalog.ModelCatalogContract` | what is known of each model (window, price, modalities, settings), read at every model call |
| `model_router` | `mas.runtime.contracts.model_router.ModelRouter` | which served model gets each model call (the choice is a name; the call goes out as it always did) |
| `object_store` | `mas.runtime.contracts.object_store.ObjectStoreContract` | immutable blobs under the sha256 of their bytes (the archive of a conversation, later checkpoints) |
| `observability` | `mas.runtime.contracts.observability.ObservabilityPlugin` | a sink that records what the run does, beside the kernel log |
| `policy_compiler` | `mas.library.standard.plugins.policy_compile.contract.PolicyCompiler` | a team-level policy (who may delegate or send to whom, the budget slice of each delegation, ordered and approved steps), compiled once into the tables, carries and peers of every agent |
| `policy_importer` | `mas.runtime.contracts.policy_importer.PolicyImporter` | a customer's policy or workflow document, read once and turned into the tables (machine/v1) the runtime runs as vetoes on the scheduler's hooks |
| `provider_directory` | `mas.runtime.contracts.provider_directory.ProviderDirectoryContract` | what each provider serves, from where and when it was learned (the discovery a route table is built from) |
| `receive_api` | `mas.runtime.contracts.receive_api.ReceiveApi` | what happens to a message that reaches the agent (queue, start a turn, steer, forward) |
| `related_state` | `mas.runtime.contracts.related_state.RelatedStatePlugin` | the workspace files a session works in, kept beside the checkpoint by a pointer and put back on restore |
| `resource_probe` | `mas.runtime.contracts.resource_probe.ResourceProbeContract` | the peak memory and CPU time the host reports for the process and its ended children (the sys_stats record, the resource_limit plugin) |
| `retrier` | `mas.lab.benchmark.execution.roles.Retrier` | whether a failed run runs again and after how long, in-process and across rounds rebuilt from result files |
| `route_table` | `mas.runtime.contracts.route_table.RouteTableContract` | which providers serve a model, tool or agent name, and in what order (read at every call) |
| `run_selector` | `mas.lab.benchmark.execution.roles.RunSelector` | which planned runs a pipeline runs next, from the pool the host hands over and the scores of the scenarios |
| `sandbox_policy` | `mas.runtime.contracts.sandbox.SandboxPolicyFormat` | a sandbox policy file of one format, read as what a sandbox here can enforce |
| `scenario_generator` | `mas.lab.benchmark.execution.roles.ScenarioGenerator` | the runs an experiment plans, which every result row, resume and retry is keyed by |
| `scheduler` | `mas.lab.benchmark.execution.roles.Scheduler` | the order an experiment's planned runs are started in, and so which runs a resumed experiment runs |
| `secret_generator` | `mas.runtime.secrets.generator.SecretGenerator` | the value of a secret that mas-ctl writes into the file store when it is missing |
| `secret_store` | `mas.runtime.secrets.store.SecretStore` | the values behind the secret refs of a manifest |
| `send_api` | `mas.runtime.contracts.send_api.SendApi` | the tools an agent is given to send and delegate to other agents, restricted to the peers and groups it may reach |
| `service` | `mas.ctl.service.spec.ServiceProvider` | one kind of service the ctl service engine runs (a process, a compose project), started, probed and stopped |
| `sink_dispatcher` | `mas.runtime.contracts.sink_dispatcher.SinkDispatcher` | how the operator hands each transition to the observability sinks of a run, one bounded queue and one worker per sink |
| `skill_catalog` | `mas.runtime.contracts.context_contract.ContextContract` | the list of skills the model is told it may activate (name and when-to-use only) |
| `skill_impl` | `mas.library.skills.plugins.skill_plugin_base.SkillPlugin` | the engine that finds, activates, reads and runs the skills |
| `skill_shell` | `mas.runtime.contracts.tool_contract.ToolContract` | the tool that runs a script or a command launcher of a skill |
| `skill_tools` | `mas.runtime.contracts.tool_contract.ToolContract` | the tools the model uses to activate a skill and read its files |
| `step` | `mas.lab.benchmark.pipeline.core.PipelineStep` | one stage of an experiment pipeline, built from a name and a config |
| `summarizer` | `mas.runtime.contracts.summarizer_contract.SummarizerContract` | the older turns of a history, compressed into text or dropped |
| `system_plugin` | `mas.runtime.system_plugins.contract.SystemPluginBase` | the tools the kernel runs for the agent (timer, inbox, human question, sub-agents) |
| `team_source` | `mas.library.standard.lib.authorize.TeamSource` | who is in a team, read by the team authorization provider at every decision |
| `timer` | `mas.runtime.system_plugins.contract.SystemPluginBase` | the timers an agent arms to hear from itself later (a message to itself when one is due) |
| `tool_provider` | `mas.runtime.contracts.tool_provider.ToolProvider` | the tools an agent may call, advertised to the model and run by name |
| `topology` | `mas.library.standard.lib.topology.Topology` | which agents of a system may reach which, expanded from a named shape at deploy time |
| `transport_classifier` | `mas.runtime.contracts.transport_classifier.TransportClassifier` | the native transport events made from the SDK spans of a protocol |
| `turn_end` | `mas.runtime.contracts.turn_end.TurnEnd` | the call a turn with no termination makes, and the bound of a request |
| `user_io_contract` | `mas.runtime.contracts.user_communication_contract.UserIOContract` | the progress updates shown to whoever watches a session |
| `webserver` | `mas.runtime.contracts.webserver.WebServerContract` | the server that serves an agent's ASGI application on a host and a port |
<!-- /contract-table -->

The table is written from the kit's catalogue (see [Verify](verify.md#contracts-the-kit-has) for what each kind guarantees). Notes on a few of them:

- `ToolContract`: tool listing and invocation. See the [reference](tool-contract.md).
- `LLMProvider`: chat-completion wire protocol (OpenAI-compatible, routed like tools). Static knobs: [`spec.models[]`](../manifests/agent.md) sampling, `reasoning`, `extra`, and the [catalog](../manifests/llm-model-catalog.md). Dynamic kwargs: `stream`, `stream_options`, `tool_choice`, `extra_body`, `extra_headers`, `extra_query`.
- `EngineContract` (LLM, tool and memory I/O), `ContextHost` (the conversation the driver and the session hold: transcript, working memory, archive; state saved as a value) and `ObservabilitySink` / `EventEmitter` (trace and JSONL event emission) are kernel protocols with no plugin kind of their own.
- `budget@v1` and the budget overlays are call-ceiling governance (`lifecycle-control.lab`); the plugin reads the kernel accounting map.

### Manifest-selected Protocol categories

Library packages declare `PluginRegistry` categories. A manifest selects a plugin by name. Current categories include `tool_provider`, `governance`, `hitl_contract`, `user_io_contract`, `skill_impl`, and the design and context categories.

- `hitl_contract` implements `HITLContract.request_approval(...)`. HITL means human in the loop.
- `user_io_contract` implements `UserIOContract.send_progress_update(...)`.
- Both default to `registry` in `library-standard`.
- A caller-supplied `InstantiationOptions.hitl_contract` or `.user_io_contract` instance wins over the manifest. This keeps interactive CLI adapters working.

Governance ingress plugins register under the `governance` category. Select them in `spec.governance[].ingress_plugins` with `type` (or `name`) and optional `chain: stop|continue`. They receive the ingress intent snapshot. They cannot access mutable kernel state.

### `engine_tool_provider` and `EngineToolContext`

Orchestration-level tools run another agent instead of calling a function. They register under `engine_tool_provider`. `library-standard` ships two variants: `delegation` (existing peers) and `spawn_subagent` (new children from pre-authored templates). Peer send is also the `send` system plugin.

A plugin in this category never receives the materialized run or the comm bus. It receives an `EngineToolContext`. The context exposes three operations and three read-only properties:

| Member | Purpose |
| --- | --- |
| `await arun_turn(agent_id, task, ...)` | Run one turn on an agent of this run. |
| `spawn_instance(manifest, *, template_id, manifest_dir=None)` | Materialize a child and return its minted id. |
| `teardown_instance(agent_id)` | Release the child, its working memory, and its ledger depth. |
| `depth` | Current spawn depth for the session. |
| `session_id` / `parent_agent_id` | Identity of the calling scope. |

The budget check lives inside `spawn_instance`, not in its callers. A third-party plugin therefore meets the same `SpawnLedger` ceilings as a shipped one. At a ceiling, the facade raises `EngineToolBudgetExceeded`. It does not return a value a plugin could ignore.

A plugin that holds this object cannot enumerate other agents, read another agent's working memory, or send arbitrary bus messages. The facade does not expose them.

Manifest-facing behaviour is unchanged. `spec.behavior.allow_subagent_spawning` and `spec.behavior.delegation_style` still decide whether the tool surface exists. This category changes only how the runtime finds and builds the implementing class.

---

## Taxonomy

The runtime groups boundaries into three families.

| Family | Meaning | Examples |
| --- | --- | --- |
| **Capability** | What the runtime can access or expose. | `ToolContract`, `MemoryContract` |
| **Orchestration** | How control flows across agents | `DelegationContract` |
| **Governance** | What is permitted | `budget@v1`, governance plugins |

For method signatures and implementation detail, see the [developer contract reference](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/index.md) in the repository. You need a clone to read it.

---

## Contract groups (developer reference)

| Group | Topics |
| --- | --- |
| Models, tools, memory | Tool and model access, prompt assembly, memory backends |
| Context | Prompt context contribution and history trimming |
| Messaging & orchestration | Delegation |
| Control & observability | Execution control, trace emission |
| Governance | Budget, policy engine, HITL |
| Design patterns | ReAct, chain-of-thought, single-pass lifecycles |

Deep dives on GitHub: [model & tools](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/model-and-tools.md)
·
[state & context](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/state-and-context.md)
·
[messaging & orchestration](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/messaging-and-orchestration.md)
·
[execution control](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/execution-control-and-observability.md)
·
[governance](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/governance.md)
·
[design patterns](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/dev/contracts/design-patterns.md)

---

## Governance (OSS)

*Governance* is the policy layer that decides whether a call may proceed. User reference: [governance.md](../manifests/governance.md) (chain, plugins). Retries, circuit breaker, `error_policy`, defaults, and logging: [reliability.md](reliability.md).

Stateful governance plugins enforce policy across turns. The paper **lifecycle-control** lab stacks budget caps, guardrails, and HITL through overlays, for example a `budget` plugin with `max_cost_usd`.

Runtime implementation: the kernel `accounting` map plus `budget@v1` (`mas.library.standard.plugins.governance.budget`).

Egress and ingress decisions on every tool, LLM, and memory call pass through two layers, evaluated in order:

1. **Declarative policies.** `GovernancePolicyEngine` (`library-standard/src/mas/library/standard/lib/governance/policy_engine.py`) matches YAML-authored `PolicyDefinition`s against the call. A policy has a trigger condition and an `action`: `hitl`, `block`, `terminate`, `log`, `modify`, `skip`, `retry`, or `blacklist`. The engine reads `spec.governance` in the agent or overlay manifest. A matched policy's own `params.message` (or `params.reason`) becomes the reported reason. Otherwise the engine builds a reason from the policy name and action.
2. **Parametric profiles.** `GovPolicyProfile` (egress) and `GovIngressProfile` (ingress) apply when no declarative policy matches. They are fixed postures such as `block-destructive`, `hitl-destructive`, and `retry-on-error`. Implementation: `resolve_egress_governance`, `egress_governance_outcome`, and `ingress_governance_outcome` in `library-standard/src/mas/library/standard/lib/governance/policy.py`.

Every decision is emitted as a `governance_decision` observability event with `hook`, `checkpoint`, `decision`, `reason`, and `policy_name`. The Governance lane and per-call badges of the multilevel trajectory plot render these events. See [pipeline-processors.md, Multilevel trajectory plot](https://github.com/ioc-project/mas-lab/blob/main/lab/docs/pipeline-processors.md#multilevel-trajectory-plot).

---

## Plugin registry (v2)

The registry maps contract IDs to Python modules and, where applicable, to Mealy machines. A Mealy machine is a state machine whose output depends on its state and input. The registered contracts in this release:

| ID | Role |
| --- | --- |
| `DesignPatternPlugin` | Reasoning pattern scheduler (ReAct, CoT, single-pass) |
| `EngineContract` | LLM, tool, and memory I/O |
| `ContextHost` | The conversation of an agent, held for the driver and saved by the session |
| `HitlResponder` | Human-in-the-loop approval |
| `ObservabilitySink` | Trace and event emission |
| `EnvelopeProduct` | Contract-call envelope (governance + observability wrap) |
| `EventEmitter` | JSONL and stderr event sinks (`library-standard`) |
| `ObservabilityExportPlugin` | Manifest-declared export plugins (`native` in `library-standard`, `otel` in `library-telemetry`) |
| `LLMProvider` | Chat-completion wire protocol (`OpenAILLMProvider`, `AnthropicLLMProvider`) |
| `EventTransform` | Boundary to native or OTel transforms |

The testkit catalogue lists the interface of each kind of contract and the checks that hold it ([Verify](verify.md#contracts-the-kit-has)).

---

## Typical call paths

In the shipped kernel, budget checks run as governance (`budget@v1` reading the kernel `accounting` map). Every call goes through the envelope (`mas.runtime.edge.envelope`): governance authorize, `EngineContract` I/O, then observability.

### Tool execution

```text
Runtime or planner
  -> ToolContract.list_tools()     # required: name, description, parameters
  -> budget@v1 (accounting map)
  -> ToolContract.call_tool(name, arguments)   # required two-arg invocation
  -> observability event
```

Optional advertise keys and `call_tool` kwargs are documented in
[tool-contract.md](tool-contract.md). Everyday calls use the required two-argument form.

### Model execution

```text
Runtime
  -> budget@v1 (accounting map)
  -> EngineContract / LLMProvider
  -> observability event
```

### Delegation

```text
Runtime
  -> DelegationContract.list_tools() and collect_context()
  -> DelegationContract.delegate()
```

---

## See also

- [Runtime manifest fields](../manifests/runtime.md): for YAML authors.
- [Schema index](schemas.md): validation schemas.
- [ToolContract](tool-contract.md): `call_tool(name, arguments)`.
- [ToolServerRegistry](tool-server-registry.md): infra connection policy.
- [Thin waist](thin-waist.md): how names resolve to plugins.
- [Mealy machines guide](https://github.com/ioc-project/mas-lab/blob/main/runtime/docs/mealy-machines-guide.md)
- [Glossary](../glossary.md): vocabulary.
- [Event model](event-model.md): why the `ObservabilitySink` / `EventEmitter` boundary records an announced stream of events instead of exposing a query interface.
- [Tutorial 14: governance and HITL](../tutorials/14-governance-hitl/README.md)
