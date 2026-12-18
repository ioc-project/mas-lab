<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Changelog

All notable changes to MAS-Lab are documented here. This branch is the
v0.2 release-prep branch after rebasing onto the latest upstream main and
reconciling the release notes with the code and docs currently on that branch.

## Unreleased
- **Behaviour change:** the plugin API debug mode is `engine.api_debug: true` in the RuntimeEngine spec. `MAS_API_DEBUG` still works for one release, with a deprecation warning.
- A table can name shared code by name (`effects`, `do`, an input `from` an effect's `answer`), join a transition the scheduler offers as a veto (a `links` entry with `role: veto`: `dp_scheduler.call`, `dp_scheduler.result`, `dp_scheduler.resolved`) and pick its inputs out of real events with `when`. Policies and workflows are such tables: the strictest answer of the tables on a hook wins, a table sees only the symbol of a call, never its arguments, and the kit proves their properties. Two examples (a refund above 100 needs a manager's approval; tool B only after tool A) are in `docs/examples/policies/`. The kernel checkpoint has a format version (2: adds the state of the policy tables; 1 is still read, a later one is refused). A kernel given a `PolicySet` enforces the tables before each call leaves (through its governance chain; a refund above 100 holds for a human, tool B before tool A is refused until A has returned: `result.consider` tells the tables what came back). `kernel_turn_cost` in the machine bench measures a whole react turn with no model (about 170 µs).
- State can travel between agents. A message has a `carried` bag next to `fields` and `headers`: only the sending host sets it, from the state of a table, and a caller cannot write it (`carried` is a link-set name). A machine says what it carries (`carries: {slice: {type: nat, max: 1000, on_send: delegate, from: sent, on_receive: granted}}`); a `Carrier` steps the table when the message leaves and when it arrives. A link claims the new capability `carries` when it keeps the bag whole (the links of one process do; a protocol on a wire only when its hop is signed); a send with carried state on a link that does not claim it is refused before anything leaves, a table that refuses to send stops the message, and the inbox door refuses a field no table takes or a value out of range. `mas-ctl verify` checks every edge of the team: each field a table sends is taken by a table of the peer, with a type that holds it, on a link that claims `carries`. It is opt-in and off unless a table declares `carries:`: a message that carries nothing, a checkpoint, a log line and `mas-ctl verify` are exactly what they were, and the checkpoint format is unchanged. A worked example is `docs/examples/budget/`.
- Resource-like state is a checked table. A `conservation` property (`parts: [live, stopped]`, `total: spawned`) says units are never created or lost, and the kit checks it on every reachable state; `children` and `wallet` state it for their counters, and a new `lock` table (free or held, at most one holder) ships with the library. A link may be `role: pool`: it draws on a counter whose owner must state a conservation property (the coupling refuses one that does not). An offered transition says which answers it takes (`offers: {call: {answers: [allow, block]}}`), and the coupling refuses a table that answers more than the owner takes.
- Links, hooks and `needs` are one mechanism, a sync. A machine's `links` say which transitions it takes part in: `role: drive` (an output of one machine is an input of another, as before) or `role: veto` (the owner offers a transition, `dp_scheduler.call`, `dp_scheduler.result` or `dp_scheduler.resolved`, and the table answers `allow`, `hold`, `block` or `end`; the strictest wins). What a machine needs is derived: the joiner of a sync needs its owner. `needs:` is removed from machine files (a file that still writes it is refused), and a sync that closes a loop (the scheduler's `answer`) is marked `feedback: true`; the kit refuses a loop with no feedback marked and a feedback that is on no loop. The `hooks:` block and an input's `event:` for tables are removed: the policy examples and the journal are migrated. Layers are derived from the syncs, so some change (`timer_inbox` 1, `host_flow` 2, `activation` 3, `dp_scheduler` 4).
- The durable journal is a table that vetoes the scheduler's call and result transitions (`mas/runtime/machines/journal.machine.yaml`, effect `journal.append`): an intent line is written before a tool call leaves and a result line before its result reaches the model; a line that cannot be written blocks the call, and every call after it. The kernel has no journal code. A table's effects get the facts of the event and the agent's services (`RuntimeKernel.add_policy(table, journal=FileJournal(path))`); a table that asks an effect is run to completion on a hook, as everywhere else.
- A plugin's machine file carries its own wiring: `external` (who feeds each input no link drives), `links` (to the machines it needs) and `brought_by` (the plugin kinds that bring it), beside `needs`. The coupling of an agent is assembled from the machines of its wired plugins (`Coupling.assemble`), and `mas-ctl verify` checks it; adding a machine edits no runtime file. The standard library's links, external sources and kinds moved from `couplings/host.yaml` into the eight machine files; that file keeps the machine list and what is about the API vocabulary.
- `engine.machine_events` (`true` or machine names; off by default, in the RuntimeEngine spec, no environment variable) makes every step a machine takes from its spec an event, `machine_step`: machine, input, control variables before and after, output, accepted or not, and the kernel event that caused it. It carries no values and reaches `events.jsonl` and the trace exporters. Off, a step costs one global read more (0.29 µs per step, unchanged); on, with no listener work, 0.9 µs. The kit checks it as MC-16 for the machines the real code runs through the engine.
- New `agent_expose` plugin `agentbridge-stdio`: `mas-ctl serve agent.yaml --infra-ref stdio.yaml` (an Application row `{protocol: agentbridge-stdio, usage: listen}`) serves the agent over the AGNTCY agentbridge `generic-stdio` line protocol (`snapshot`, `inject`, `execute`), one session per `context_id`; the row's `max_request_bytes` (default 1048576) and `max_response_bytes` (default and maximum 65535, the most the agentbridge accepts) set the line limits. The conformance kit calls an exposure through a line client when it declares `kit_client = "stdio"`.
- `context_compaction` events now reach the run's `events.jsonl` (they were only logged when the assembler had no agent, which is the case in a normal run).
- `limit_applied` events now reach the run's `events.jsonl` (like `context_compaction`, they were only logged when the assembler had no agent, which is the case in a normal run).
- The fold of history at the end of a turn now uses the model and window the last assembly resolved (it used the fallback window when the agent's model was `any`). Live-turn compaction keeps fewer than `keep_rounds` rounds when the newest ones alone are over the threshold, so the request is not one the provider refuses.
- `summarizer: {type: llm, params: {max_input_tokens, on_overflow}}` validates: the two limits the summarizer already read (and the docs describe) were refused by the agent schema.
- The tool rounds of a live turn are folded like history. `spec.context_manager.params.compaction` (`in_turn: summarize`, `threshold_ratio: 0.8`, `keep_rounds: 2`; filled in by `mas-ctl compile`) replaces every round but the newest `keep_rounds` by one summary once the request reaches the threshold of the input budget; before, the token trim dropped the oldest rounds. `in_turn: trim` keeps the old behaviour. `on_provider_overflow` (`retry`, the default, or `fail`) sets what a provider refusal of the prompt does (see the next entry). Each compaction (history, live turn, provider overflow) leaves a `context_compaction` event.
- A provider error saying the prompt is too long (for example `maximum context length is 131072 tokens ... at least 122881 input tokens`) no longer ends the call at once. The engine raises the model's token scale (the provider's count over the estimate, at least 10% more), assembles the request again so the context manager trims or summarizes to the smaller budget, and retries once. A second overflow fails with `CONTEXT_LENGTH_EXCEEDED` as before.
- **Behaviour change:** `mas-lab benchmark run` (and `--dry-run`) refuses a lab that leaves something that changes its result to the machine. The lab names its model (`models: {main: <model>}` or `model:`), and any generation limit (`models.generation`), runtime engine or pipeline step that changes behaviour (fault injection, retry, ...) is set by an infra file the lab carries (scenario `infra_refs`, inside the lab folder). The infra of the machine only routes: endpoint, key, name mappings. A cache or a scheduler changes no result and is allowed anywhere. `--allow-non-reproducible` runs such a lab anyway, with a warning that says what. Every shipped lab, tutorial and test fixture passes without the flag.
- A turn cut on purpose (a kill switch, a timer) ends with `finish_reason=cancelled`, no longer `error`, so a benchmark run it cuts is not an error run.
- A lab run's cache key is built from the compiled infra: the model mappings, the `generation` limits, the pipelines and the rows. It no longer holds the paths of the infra files, their digests, or the `api_base` of an endpoint. Changing a model or a limit in the infra changes the key (a rerun used to replay the old traces); the same infra from another folder, or behind another URL, gives the same key. Runs cached before this change are recomputed once.
- **Behaviour change:** a plugin uses only the APIs it declared (`USES`, a group such as `children` or one API such as `timers.arm`). The host wires each API once, when it wires the plugin: a declared API is the host's own function, an undeclared one refuses with a typed, value-free `ApiNotDeclared` and one `api_refused` event, and the machine behind it never sees an input. Every group has a host door: `timers`, `inbox` (`enqueue`, `wake`, `refuse`), `delegation` (`send`, `send_wait`, `answer`, `headers`, `group`, `sender`; an undeclared header or group is refused, not stripped), `model` and `tools` and `steer` (a summarizer door, and a kernel gate on what a design pattern asks for), `hitl`, `children`, `identity`, `export`, `process` (exporters, the stdio loop and the HITL registry reach the network and processes only through the host) and `state` (memory and checkpoint stores). The context an assembler returns and a tool a provider serves are host-called, not APIs. New machines `children` and `wallet` give the `children` and `identity` doors a table the kit checks. Every library plugin of every kind declares `USES`; the old flags (`STARTS_CHILDREN`, `wakes_on_enqueue`, `refuses_messages`, `calls_model`, `STARTS_PROCESS`, `EXPORTS_TO_COLLECTOR`, `ANSWERS_BY_ITSELF`, `CARRIES_SENDER`, ...) still count for one release, with a warning, when a class sets one. `MAS_API_DEBUG=1` adds a check per call and a state check on each refusal. The kit gains `ET-14`, `IS-58`, `TM-16`, `SM-13`, `DP-36`, `AL-14`, `OB-16`, `HC-12`, `SN-12`, `AC-18`, `RC-15`, `ME-17` and `CS-12`, and `mas-ctl verify` checks that every external input of a machine is owned by a plugin API or by the host alone. See [Plugin APIs](docs/references/plugin-apis.md).
- **Behaviour change:** the LLM cache key is the prompt and the model's canonical id (its id in the model catalog), no longer the leaf name, the model name the infra serves and the endpoint. The same model through two endpoints, or under two infra names (`bedrock/...`, `azure/...`), now shares its cache entries; two different models still never do. `infra_model_name` (was `canonical_model_name`) is the name an infra calls its endpoint with, and `canonical_model_id` gives the catalog id; a model the catalog does not know keeps the name it was asked by. Cache entries written since the routed key (leaf, model, endpoint) miss once and are rewritten; entries written before it still hit while there is one leaf.
- The steps of the `extensions` and `lifecycle-control` labs declare `uses` (none reach a model, the network or a database), and a test keeps it so. Their figure code is lint clean: unused variables dropped, `zip(strict=False)` made explicit, long SVG lines allowed in one file.
- A layer can declare what it `provides` and what it `requires_below` (capability names, as class attributes or `attributes` of its library row). A call pipeline or an agent stack where a need is not met by a layer under it refuses to build, naming the layer and the capability; priority still orders the chain. The `identity` layer provides `identity`; the declaration is schema-checked, `mas-ctl` refuses an unmet need when it binds a chain, and the call layer kit (CL-01) checks the declared names. ctl no longer imports `library_ioa`: a protocol plugin that can find a problem in its Application row (A2A: the gRPC extra is missing) declares `row_issue` on its card and ctl asks it. Two strengths: `requires_below` (strict, bind refuses; give a `why`) and `recommends_below` (never refuses; advice line in the `mas-ctl compile` header). Declaring is optional: a layer that declares nothing is accepted and runs as before. The bind error names the layer, the missing capability, the installed layers that provide it and the fix; `mas-ctl validate` suggests the exact `requires_below` line for a layer that reads like it needs one, and fails a declaration that nothing provides or that contradicts the class. New guard `tests/test_decoupling.py`: generic code imports no `library_ioa` and names no tool, a plugin does not import another plugin, no package imports another's private name (exact lists, which can only shrink).
- A judge no longer shares the agents' model limits. `eval_mce` and `propose_prompts` take `infra_refs` (infra files, relative to the experiment) to call their model through their own endpoint, key and model list; without it they use the workspace infra, as before. Their calls always run under their own `llm_scheduler` buckets (owner `pipeline`): the limits of the infra they resolved, never installed for the whole process any more, so a judge cannot take a slot from, or change the limits of, the agents it scores. **Behaviour change:** a judge whose infra sets no `llm_scheduler` limits is not limited (it used to share the agents' policy). `eval_mce` and `propose_prompts` record `model_calls` (by model) in their step metadata, and the end of a batch prints them per step (`Pipeline model calls (own infra and limits)`), apart from the agents' calls. New `SchedulerPolicy.for_owner` and `policy_from_pipeline`.
- The question `mas-lab benchmark run` asks before a run of more than 500 executions gives the numbers of that experiment: the count and its scenarios x items x runs, the lower bound on model calls, and the pipeline steps that use a model. It no longer says every run is judge scored.
- Every pipeline step type can declare the infra it uses, `uses` (`llm`, `embeddings`, `http`, `db`, or none): under `attributes` in its library entry, or on its class for a step named by class path. A step that declares nothing still runs; the experiment logs a warning naming it and the large-run question says it cannot tell whether it calls a model. A capability that does not exist is refused. A test reads the source of every shipped step and fails when it reaches a client it did not declare.
- `authorizer` conformance kit (AZ-01 to AZ-10): deny by default for callers outside a finite list, fail closed when a team source or a named policy fails, no mutation of the claims, same answer for the same caller, value-free codes. The five built-in providers pass it (`mas-ctl verify --plugin static --kind authorizer`). The `static` list and the `team` names have no length cap.
- `mas-ctl verify` and `certify` check the `did_key` and `agentbridge` identity schemes with a fixed test key, as they do `signed_badge`.
- Every machine spec says `needs:` (the machines whose symbols or state it uses; `needs: []` when none; a spec without it is refused). Every link of a coupling must join two machines of which one needs the other. No layer is written anywhere: a machine stands one layer above the highest machine it needs, so putting one in between moves the ones above it. The coupling refuses a `needs` that names a machine outside it or that loops, and the layers are written into `docs/references/trust.md` from the specs.
- `engine.verify_machines: true` (RuntimeEngine spec; off by default) puts every step of the kernel to a spec and raises `ShadowMismatch` when the spec does not allow it; the runtime tests pass under it, and no step is let through. A step of the `react` pattern is held to `dp_scheduler`; a step of any other pattern, several calls at once, calls queued behind a held one or a result parked for a human is held to the new `dp_laws`, the moves every pattern may make (a call sent is a call waited on, a paused kernel sends nothing, an answer ends the turn, an abort leaves nothing behind). Nothing is skipped any more (`shadow.SKIPPED` and `shadow.JUDGED` are gone; `shadow.JUDGED_BY` counts the steps each spec judged). The scheduler spec now also states a steer refused while a call is held, a pattern that fails while it takes the user's text, a model call held for a human, governance ending the session at the first model call, and a late return while a call is held.
- The timers of the inbox host (`ReceiveHost.set_timer`, `cancel_timer`, a due timer) take their decisions from the `timer_inbox` spec: whether a timer is armed or replaced, whether a cancel finds it, whether a due notice puts a message or is a stale one. The host keeps the due time and the token.
- A Mealy machine is a spec the runtime runs, not Python written twice. `mas.runtime.machines.spec` reads a `machine/v1` YAML file (`docs/schemas/runtime/machine.schema.yaml`: variables with domains, inputs, rules with guards, updates and outputs, observations, `spec:` citations, whole-machine `properties`), compiles each guard and update once into a closure and steps by `step(spec, state, input) -> (state, output)` over a plain state tuple; the spec is immutable and shared, the host owns the state under its own lock, and a checkpoint is encoded and decoded from the spec's variables. Counters are `nat` (no upper bound); only the checker's walk caps them. The activation slot (`lib/comm/activation.py`) now calls the engine (the hand-written step is deleted; engine and old step agreed over 400,000 steps), and the scheduler, both batch machines, the timer inbox and the host flow are specs in `mas/runtime/machines/specs/`. A coupling spec (`couplings/host.yaml`, `mas.runtime.machines.coupling`) replaces the Python port tables and delivers an output to the linked inputs in a fixed order; a plugin can ship `<module>.machine.yaml`, which `mas-ctl verify` and `python -m mas.testkit.validate check-machine` refuse when it breaks a rule. The tables of `activation-state.md` and `timer-events.md` are written from the specs (`python -m mas.testkit.machines.docs`), the specs are in the hash of every certificate that ran against them, and a step costs about 0.3 µs (`python -m mas.testkit.machines.bench`; a test holds it to a ratio of a hand-written step).
- `secrets.generate` in `config.yaml` (and `mas-ctl secrets generate NAME... --type TYPE [--param KEY=VALUE]`) writes a secret into the file store when it is missing, made by a `secret_generator` plugin named by its required `type`: `ed25519-seed` (a base64 Ed25519 seed for an identity scheme's `key`) and `random-bytes` (`bytes` and `encoding`, both required) are built in, each with a `PARAMS_SCHEMA` that `mas-ctl` checks, and the `secrets` block is now in `config.schema.yaml`, and a third-party generator is used by naming it. The contract is `SecretGenerator` (`generate(ref, params) -> bytes`, pure); only `mas-ctl` generates, the runtime still only reads. A name that exists is never touched (two processes generating one name end with one value), and the lab controller builds its store the same way and refuses a job that asks for entries it did not create.
- `count` on an agency entry has no upper limit any more (it was 256); it must still be an integer of at least 1. Expanding a group no longer scans a list for each member, so a count of thousands stays linear.
- New infra kind `Authorization` (`policies: [{id, provider, params}]`) and plugin type `authorizer`: who may call is a policy, apart from the identity scheme that proves who the caller is. A chain row names one with `authorize: <id>`; `mas-ctl` refuses an unknown id. The identity layer decides after the scheme verifies and publishes one value-free `identity.authorize` event per decision (`refused:not_authorized` on a denial). Providers in library-standard: `static` (`allow`, `humans`), `any-authenticated`, `team` (a member of an external team, read through a service the host gives), `all` and `any`. A SLIM link with `auth_mode: scheme` admits a connection with the same policy. `mas-ctl validate`, `identity list` and `identity check` cover the kind.
- **Behaviour change:** the `did-key` and `agentbridge` schemes no longer take `members` or `humans` (a spec that sets them is refused as invalid params): they proved a key and also said who may call. `Verified.commit`: a scheme returns a callback that the identity layer calls once the policy accepted the caller, so `agentbridge` stores a seal's nonce only for an accepted sender. A scheme that admits any holder of a valid key (`Verifier.ADMITS_ANY_HOLDER`) refuses to serve a row with no `authorize`; the policy `any-authenticated` says anyone. `agentbridge` always puts a verified human in the claims.
- SLIM layer `tls_ca`, `tls_cert`, `tls_key` (library-ioa): file paths of a CA certificate and, with it, a client certificate and its key (the last two go together), so the link reaches a node that needs a private CA, or mutual TLS. The files must exist; https only, not with `dev`; the link then trusts only that CA and uses TLS 1.3. Needs slim-bindings with `TlsClientConfig` (3.5); an older one is refused at start with the install hint.
- SLIM layer `auth_mode: scheme` (library-ioa): the identity of every SLIM app comes from an identity scheme (`scheme`, `scheme_params`) that implements `slim_identity()`, built with slim-bindings' custom identity (`Service.create_app_with_custom_identity_async`, needs slim-bindings 3.5, in the new `did-key` extra; the `slim` extra keeps its floor of 3.3.6, so `uv.lock` moves slim-bindings from 3.3.9 to 3.5.0). The `agentbridge` scheme provides the identity of the AGNTCY agentbridge: a self-issued DID-JWT (`aud` `polis-slim-did-jwt/v1`, `pubkey` bound to the app's session key, 300 s) admitting the keys the row's `authorize` policy allows and the agent's own did. A scheme that cannot be built reports its code and reason. `shared_secret` stays the default and is unchanged.
- New identity scheme `did-key` (library-ioa): an agent is its own Ed25519 key, shown as a `did:key` and a signed DID-JWT (EdDSA, `iss` = `sub` = the did, a required `aud`, short ttl). The verifier requires `aud` to equal its audience, `iat` and `exp` finite and not in the future, a lifetime of at most its ttl plus 30 s, and the host clock; it refuses a token that carries a SLIM `pubkey` claim and a `kid` that is not a valid `did:key` (a small-order point included). The key is a secret ref (a PEM or a base64 32-byte Ed25519 seed). Needs `cryptography`, in the `did-key` extra (`pip install mas-lab-library-ioa[did-key]`); without it the plugin reports the missing package.
- New identity scheme `agentbridge` (library-ioa), `did-key` plus the conventions of the AGNTCY agentbridge, kept apart from the generic scheme: `seal` and `open_seal` read and write its signed DID-proof message envelope (a task text to a listener that asks for one; the audience is required, the nonce is at most 128 characters, and the seen nonces are bounded, in memory, and forgotten by a restart); a human binding (`binding` certificate, or `human_key` that signs a 300 s one at each seal) goes in front of the message for a listener that admits agents by human DID, and `open_seal` verifies it (at most 7 days ahead, not revocable) and puts the human in the verified claims; `require_seal` (on with `seal_to`) refuses a message that is not a sealed envelope; `seal_to` (a `did:key`) seals the text through the identity layer and asks for the `a2a-dst-did` metadata, and refuses a call with no message text; it is also the SLIM app identity of agentbridge (`aud` `polis-slim-did-jwt/v1`).
- `a2a-rpc` row param `peer` (a map of target agent to a full SLIM name, for a peer that is not `<identity>/<agent id>`); the layer adds the extra message metadata a scheme above asks for (`Evidence.meta` `a2a/message-metadata`, text to text, refused if it names a key the layer sets), and names no field itself.
- A SLIM connection label is `slim-` and 12 hex characters of a hash of the agent name. The bindings accept only lowercase letters, digits and `-` in a label, and an agent named after its did:key (base58, with capitals) used to crash at start; no character of the name is rewritten any more.
- `bind.agents.<id>.input` in a Flavour: the chain an agent receives its user input on, apart from its `agent_comm` chain. `serve`, `chat`, `tui`, `run-mas` and the benchmark runner host it without `usage: listen`; `params` keyed by a row apply to either chain. A message that arrives on it carries `x.mas.input: user` (dropped from messages that arrive any other way), a label for plugins and traces: nothing acts on it yet. `mas-ctl infra resolved` shows each chain as `row (protocol) → row (protocol)`, bottom first, with an agent's input chain on its own line.
- `mas-ctl serve` hosts an agent that the Flavour puts on a chain (for example `agent_comm: [team-relay, a2a]` with `usage: listen`) and stays up until SIGINT or SIGTERM; before, only `run-mas` could host it, for the length of a run. It is refused with a message when it is not served on its chain (`usage: listen`), when it has `spec.loop`, or with `--no-control` or `--control-dir` (a chain advertises no control endpoint). A chain that fails to start is an error message, and the listener, recorder and instance are closed on every exit.
- One mechanism to change a live session. A plugin's library row declares `attributes.effects.reads` and `writes` in the path vocabulary of the CLI `--set` overrides (`.agent.spec.models[*].temperature`, `.session.queue`); the manifest is read when the plugin is attached and refused if a path does not parse or the Agent schema does not declare it. Every control call has a declared effect, and the handle `ctx.plugin_control(type, name)` can do only what its row declared. A change to the running spec is a list of `PATH=VALUE` assignments applied by the override code (`set_spec_values`); the session checks the paths the change actually touched against what the caller declared, requires a reader for each (a change nobody reads is refused instead of ignored) and refuses a result with a new schema error or a model-catalog refusal (`REJECT`, a fourth verdict of the spec machine). The `environment` governance plugin takes its handle this way. The LLM engine resolves temperature, sampling, output limits, `extra` and reasoning itself from the spec (ctl no longer passes them) and takes them again on a model call when the spec's content hash moved. New page `docs/references/live-changes.md`; `docs/manifests/llm-reasoning.md` leads with `reasoning.effort` and lists the deprecated spellings at the end. `reasoning_effort` on a model row is now in the deprecation registry and the schema. A control handle has one scope, its `reads` and `writes` (the `methods` list is gone); state maps (`.state.<map>`), context and working memory use the same `effects` block (the `maps` block is gone); `mas-ctl validate` warns on a session plugin that declares no effects. The path parser moved to `mas.runtime.spec`.
- One deprecation registry (`mas.runtime.deprecation.DEPRECATIONS`) lists every flag, manifest key, plugin type and lab shape that still works but is going away: what it is, what replaces it, the release that deprecated it (`since`, 0.3 for all today) and the first release that no longer accepts it (`removal`, 0.5, or none for `delegates_to`, which is kept). Every deprecation warning reads its text from it, the lab's `NOTICES` table is gone, and `docs/references/deprecations.md` is generated from it. A test fails when the installed version reaches a row's removal version, so the old code and the row are deleted together. Warnings now start `Deprecated since 0.3, removed in 0.5: <what>. <Replacement>.` followed by where it was seen. Every schema property marked `deprecated: true` names its row with `x-deprecation`, and a test fails if one does not.
- `mas_ctl.run_dir` in `config.yaml` (workspace or user file) keeps every `chat`, `tui`, `serve` and `run-mas` run in its own folder, named by a pattern: `{name}` (the agent or MAS name), `{date}`, `{time}` and `{id}`, for example `runs/{date}-{time}-{name}`. `--run-dir DIR` still names one folder and wins; `--no-run-dir` keeps none for one run. A folder that already holds a run is refused, not overwritten. Unset keeps today's behaviour: no folder.
- `--control` takes the name of a Control MAS Lab ships: `--control native`, `otel`, `native-otel` or `off` (observability), `with-hardened`, `openclaw`. A file of that name in the working folder wins, and an unknown name lists the bundled names. New bundled Controls `observability-otel`, `observability-native-otel` and `observability-off`. The deprecation warnings of the `--events*` flags name these.
- The model data also holds each model's context window (LiteLLM `max_input_tokens`, models.dev `limit.context`), and covers every model either source lists, not only those with cache facts. A model the curated catalog does not list (for example `claude-sonnet-4-5`) now resolves its window from the data, so `mas-ctl compile` writes it and a run no longer warns about the 128000-token fallback. Order: the spec, then the catalog, then the data, then the fallback. `CacheFacts` is renamed `ModelFacts`.
- `--run-dir DIR` on `mas-ctl chat`, `tui`, `serve` and `run-mas` keeps a standalone run in a folder, as a lab run does: `run.json` when the agents are built (manifest, overlays, override paths, prompts, Flavour, `--model`, seed, MAS Lab version and commit, and the `model_data` each agent's cache markers were decided on), `traces/events.jsonl` while it runs (in the folder unless `--events-file` names another place), `result.json` when it ends (status and exit code). One decorator (`run_dir_option`) gives the four commands the flag, so they keep the record the same way. Without the flag nothing changes. The MAS Lab build record moved from the lab to `mas.ctl.run_record`; `mas.lab.benchmark.cache.version` no longer exports `mas_lab_build`.
- `--events`, `--no-events`, `--events-file`, `--events-stderr` (`--events-stdout`) and `--events-format` are deprecated on `chat`, `tui`, `serve` and `run-mas`. They work as before and print a warning that names the replacement: `--run-dir` for the events file, a Control for the plugin set. `chat`, `tui`, `serve`, `run-mas` and `compose` now declare their shared flags once (`mas.ctl.cli.common_flags`); no flag, alias, default or type changes.
- A run's lifecycle under pause and abort is now stated (`docs/references/run-lifecycle.md`) and held for the inbox, the agent slot and the kernel's entry. **Defects fixed:** the inbox ignored the lifecycle, so a queued message started a turn into a paused kernel, which dropped it without a trace (a message lost); `run_user_text` on a paused or aborted kernel now raises `SessionPaused` or `SessionAborted` instead of returning an empty trace; a queued batch that failed to render kept its agent slot started and its messages unanswered. The inbox now follows its kernel: paused, it queues what nobody waits for and refuses a call; resumed, it serves the queue in order, once; aborted, it refuses the queue (telling each sender), drops its timers and parked turns, and refuses everything after. Checked by RC-14 of the receive API kit and new kernel, inbox and `mas-ctl` tests.
- Testkit: the agent-comm check AC-15 expects a paused agent to refuse an input.
- `max_input_tokens` of the `llm` summarizer caps the estimated size of the summary call, so a long history cannot exceed the summary model's context. Unset, the cap is worked out from the summary model: its context window from the catalog, less the room for its answer and the context manager's safety margin; a model the catalog does not know gets no cap and the whole history is sent. The oldest messages are left out, the newest kept. Checked by the summarizer contract (SM-12) with mutants.
- No limit decision is silent. A summary call that is trimmed or dropped, a model with no known window (no cap), and an archive chunk refused by `mas_ctl.archive.max_bytes` each leave a `limit_applied` record (limit, action, value, sizes). `on_overflow: trim` (default) keeps the run going; `on_overflow: error` (summarizer param; `mas_ctl.archive.on_overflow`) stops it with `SummaryInputOverflow` / `SummaryUnavailable` / `ArchiveFull`, an error that names the limit and the numbers. Turns dropped for want of a summary (no engine, an empty answer, no summarizer, the `drop` summarizer) and a failed summary call (turns kept verbatim) each leave a `summary_unavailable` record, and a chunk refused at a turn commit is recorded when the compaction that follows runs, not at the next request.
- `mas_ctl.archive.max_bytes` caps the conversation archive on disk: a chunk that would take the folder past it is not written and stays in memory, one warning is logged, the run goes on. Checked by the kernel-limits contract (KL-07, KL-08) with mutants.
- The lab's shipped-trace test no longer asks git for the list of files.
- A plugin is compliant or it is not: there is no grade for a plugin (grades are for a spec). Its certificate holds only the invariants of its contract, the ones every plugin of its kind must hold plus those of the optional features it declares: a plugin that arms no timer has no timer invariant. `certify-all` fails on a violated invariant, on an invariant of the contract that did not run, and on a plugin the kit cannot build. The kits now build what they lacked: a mesh and fake peers for agent communication, fake stores and servers, an emitter reader, refusing states, and the config and inputs of the pipeline steps.
- `certify-all --jobs N` certifies N kinds at once; the plugin-certificates workflow certifies in 4 processes and runs the testkit's own tests in a separate job beside it.
- `mas-ctl compile` writes `model_data` under each model row that names a model: the prompt-cache facts of that model (`caching`, `mode`, `min_tokens`), the version of the model data, and the default cache markers decided on them (`prompt_cache_breakpoints`) with the source that decided (`decided_by`: model catalog, model data, your own row value, or the protocol default). A run takes the markers from this record, not from the data file, so a newer data file changes nothing for a compiled spec; a value on the row still wins. A lab run writes the records into its `run.json` as `model_data` and leaves them out of the run hash. `prompt_cache_breakpoints` is no longer copied into any provider payload.
- Model data inside `mas-runtime` (`llm-model-data.json`, about 2,500 models): whether each model supports prompt caching, whether the caller marks the prefix (`explicit`) or the provider does (`automatic`), the shortest cacheable prefix and the cache read and write prices. It merges LiteLLM, models.dev and our own facts (`llm-model-facts.yaml`); `scripts/sync_model_data.py` rebuilds it, and the runtime never fetches either source. A model the curated catalog does not list now gets the default cache markers only where the data says `explicit` (before, Anthropic marked every model and Bedrock none); a `prompt_cache_breakpoints` value in the spec still applies. LiteLLM's MIT notice is added to `NOTICE`. A weekly `Model data` workflow (also `workflow_dispatch`) refreshes the file and opens a pull request when it changes.
- `mas-ctl compile` writes each agent of a MAS as a run builds it: `spec.agency` (the ids of the MAS's agents, now a valid Agent field, so the file validates) stays in the agent, and an agent that names no model takes the MAS's model (and the model limits resolved for it). A test compares every compiled agent of a MAS with the agent a run loads.
- `mas-ctl compile -O` never writes outside its output folder: an agency `ref` that is absolute or contains `..` is written as `agents/<id>.yaml`. Only the file-path fields of an agent (tool, skill, context and subagent-template refs, `module_path`) are rebased; an overlay tool ref is read from the overlay's own folder (not its parents, and not outside the project), and a library-ref manifest (`samples:…`) anchors overlay tool refs at the library folder.
- `mas-ctl compile`: a written tree, bundle or agent file resolves its relative tool refs (`./…`, `../…`) from where it is written, so `mas-ctl validate` passes on the output; a tool ref an overlay adds is read from the overlay's folder at any depth; the header lists the run-time settings the file does not carry (`max_gov_retries`, the governance profiles, the RuntimeEngine queue depth and tool worker) under the spec that owns each, per agent; `--no-defaults` no longer injects `communication.peers`, `agency` or tool names. `docs/cli/compile.md` has the table of which spec owns which setting.
- **Behaviour change:** more defaults are gone: the A2A client timeout (was 10 s; now the transport budget of 30 s to connect and 300 s between bytes read, shared with the LLM client and the `http` layer through `mas.runtime.transport.http_timeout`), the `stdio-harness` reply timeout (was 60 s), and the lab controller's per-request timeouts (60 to 300 s, capped at 1800). `llm_scheduler` `timeout_s` and a pipeline `max_scheduled_batches` of 0 or less are refused instead of being read as another value. Library API removals, with no shim: `SchedulerPolicy.timeout_s` no longer defaults to 300, `HttpLlmProtocol.default_timeout` and `protocol_http_steps(default_timeout=...)` are gone, and `mas.lab.controller.constants.MAX_TIMEOUT` is gone. The JSON schemas no longer state the removed defaults.
- **Behaviour change:** a pipeline's `max_scheduled_batches` is unset by default (it was 8). Set it in a pipeline that schedules batches in a loop. A batch scheduling batches is still cut at a nesting depth of 3.
- **Behaviour change:** four more default timeouts are gone, so nothing cuts a run you did not ask to cut: the LLM HTTP timeout (was 120 s; unset, the http transport's own budget of 30 s to connect and 300 s between bytes read applies), the `http` agent-comm layer timeout (was 30 s), the `llm_scheduler` `timeout_s` wait for a slot (was 300 s) and the `local-group` `reply_timeout_s` (was 120 s). Set the key to bound it. Kept, and listed with the reason in `docs/references/defaults.md` ("Timeouts, retries and loops"): the skill sandbox ceiling (30 s, at most 120 s; one pair of constants instead of nine copies), the SLIM link waits, the identity token exchange, and the retry, circuit-breaker and round values that act only where the spec declares that layer or pattern.
- **Behaviour change:** hardening is spec, not a mode. Removed: the `spec.hardening` Flavour block (`profile`, `waive`), the named hardening checks and their report, `mas-ctl hardening list|check`, `mas-ctl validate --profile`, and the refusal of a session or a listener that failed a check. The bundled `prod` Flavour now sets only `require_usage`; the new bundled `prod-hardened` Flavour is `prod` plus the `with-hardened` Control (call ceilings, undeclared tool and peer refusals, typed ingress retry), which `prod` used to attach; the limits an agent spec carries are set in the agent or an overlay (`docs/references/hardening.md`). The `gov_hardening_profile` plugin is now `gov_egress_allowlist`: it takes only `allowed_hosts` (required) and blocks a tool call to any other host; `profile`, `waive` and `report` are gone. A Flavour (or a Flavour overlay) that still sets `spec.hardening` is refused, by the loader, by `mas-ctl validate` and by the overlay merge, with a message naming `--flavour prod-hardened` and `docs/references/hardening.md`; it is never ignored in silence. The allow-list also blocks a call whose arguments have more than 256 strings or nest deeper than 8 (it used to stop reading there and let the rest through), and reads `//host/path` references as urls.
- The production levers have checks, not only tests. `mas-ctl verify --plugin confined` holds all 14 `execute_sandbox` invariants on macOS (with `timeout_s`, `deny_network`, `deny_signals`, `deny_read`): the three that read host memory (XS-01, XS-02, XS-08) are asked through a pipe, the exception's type and arguments and a return value instead of being skipped for a sandbox that runs the body in a child. The `confined` sandbox takes the options `deny_network`, `deny_signals` and `deny_read` (a list of paths the body cannot read; XS-14), which a `Sandbox` infra row gives as `params` (Seatbelt and Landlock on a real Linux 6.12 kernel tested; Landlock needs kernel 6.7 and 6.12 for the network and signal options and refuses what it cannot enforce); it stays a write-only confinement by default and its Linux Landlock backend was run on a real 6.12 kernel (aarch64). `mas-ctl validate` checks these options (the `Sandbox` row has a schema for `confined`, and a typo such as `deny_netwrk` is refused); a relative `deny_read` path starts at the row's folder, like `root`.
- **Behaviour change:** the execute sandbox is a runtime fact, not a key of the Agent. The `spec.execute_sandbox` key of the Agent manifest is removed with no deprecation (`mas-ctl validate` refuses it, the parser ignores it). Declare a `kind: Sandbox` infra row (`plugin`, `root`, `params`, or a `policy: {type, ref}`) and bind it with `bind.sandbox` (or `bind.agents.<id>.sandbox`) in the Flavour. New plugin kind `sandbox_policy` with three formats: `native` (the options of `confined`), `srt` (the settings file of Anthropic's sandbox-runtime) and `oci` (an OCI runtime `config.json`). A file that asks for more than `confined` enforces (a domain allow-list, seccomp, mounts, read-only paths) is refused when the session starts, never run with less. The kit `sandbox_policy` holds every format to SB-01 to SB-08. New page `docs/manifests/sandbox.md`.
- Governance kit: GV-19 and GV-20 hold a plugin's limit on a measured quantity (the `budget` tokens, cost and session time, `resource_limit` memory and CPU time): passes within the limit, refuses with a reason once over and keeps refusing, lets the answer to the client through, and does nothing when the limit is unset. `mas.testkit.contracts.kernel_limits` (KL-01 to KL-06) holds the kernel's own limits (tool `timeout_seconds`, `engine.timeout`, `traces.max_bytes`, the `sys_stats` record); each has a mutant that removes the enforcement.
- `mas-ctl verify --plugin NAME` checks a registered plugin against every contract it implements; `--kind` narrows the contracts and `--only` the invariants. `--plugin KIND TARGET` works as before.
- The Mealy machines are checked against the design documents and as a whole, not only against the code. Each input and rule of a table cites the row of `kernel-invariants.md`, `activation-state.md` or `timer-events.md` it encodes (`spec:` in the table, in the JSON export too); a documented row with no table row, or a table row with no document row, fails (MC-14). New tables: the host flow (timer, inbox queue and activation slot together, driven on the real inbox and its worker thread) and a parallel batch with a call held for a human (calls in flight before it, calls queued behind it, a pause, a resume, an abort) and a parallel batch in which governance retries one call (each call sent once, with its own arguments). The scheduler table gained `hitl_skip`, `hitl_schedule`, `hitl_terminate` and an answer to an unknown request, including the stricter-answer-wins rule while paused. MC-15 checks properties of the whole table: a turn can end, a paused machine sends nothing, no queued message is lost, no call is left behind. No kernel defect was found. `mas-ctl verify SPEC` also reports the machines the spec's plugins bring and whether their declared ports match. [What you can trust](docs/references/trust.md).
- **Behaviour change:** a model call is sent with the temperature the spec configures, on every call. The runtime used to send `0.0` instead whenever the call followed tool results, which in a tool-using agent is every call after the first: `temperature: 0.6` applied to the first turn only, and the request on `llm_call_start` showed the silent value. `sampling_temperature` is gone. Runs that set a temperature on a tool-using agent now sample at it; their results and run-cache entries change. A tool spec without `timeout_seconds` no longer emits one in its descriptor, so tool-spec digests, and any cache key built from them, change too.
- **Behaviour change:** MAS Lab sets no limit of its own. Removed defaults: a `state_machine` step cap (50), `subagents` `max_spawns` (8) and `max_depth` (3), the automatic-backtrack cap (3), the lab `executor.timeout` (300 s), the inbox/turn wait (120 s), and the advertised tool `timeout_seconds` (30). A run with no limit set has none; a run that loops now spends tokens until you stop it. The production posture sets them in the spec: the `with-hardened` Control carries the call ceiling; the other limits are set in the manifest. `docs/references/hardening.md` lists every limit and where it is set.
- `mas-ctl compile` of a MAS: the written MAS no longer gets a `spec.models` row and an agent file no longer carries `spec.agency` (both made the output fail `mas-ctl validate`), and `--override '.mas.spec.models[0]...'` works on a MAS with no models. Model rows that name a model now show the `temperature` a run uses; the default `0.7` is one constant, `DEFAULT_TEMPERATURE`.
- A `state_machine` table without `max_steps` has no limit on state entries (it was capped at 50 without being asked). Set `max_steps` to cap it. `moderated_rounds` no longer adds a `max_steps` of its own (`10 * max_rounds + 20`); `max_rounds` is its bound.
- `llm_scheduler`: `burst` sets the token-bucket size (`1` spaces calls evenly at `requests_per_minute`; the default is unchanged, a minute of calls), a call waits until its token is due instead of polling, a wait never lasts past `timeout_s` (it overshot by up to a second), and a batch prints what pacing cost the calls (`pacing: … mean wait …`, counted across processes). With `admission: gauss` at the same rate, a simulated 16 calls/s limit is filled to 76% instead of 38%, for a mean 0.2 s wait per call. See `docs/manifests/llm-scheduler.md`.
- Admission control for lab experiments: an `admission` plugin role decides when a run may start, so an experiment stays under what its endpoint accepts. It never delays a model call, only the start of a run. `fixed` (default) is today's `schedule.parallel_scenarios`; `gauss` measures the rate of model calls and admits more runs only while it stays under a `target` by a margin of `sigmas` standard deviations (`epsilon` is the same as a probability), ramps up by steps (`growth`), and lowers its target when a gateway refuses a call (`experiment.admission`). A run whose model call a gateway refused ends in `error` with the reason and is no longer retried in the process, where the retry ran at the same load and stretched the run's time; `mas-lab benchmark runs retry` runs it again. A 401 or 403 counts as a gateway refusal only when its body is an HTML page or its `server` header is `awselb`; a 403 with a plain-text or other non-HTML body is a refused credential again, not retried.
- A refused model call says why: the error of a failed LLM request now carries the reason the server gave (its `error.message`, or the text of the page a gateway in front of it returned), on one line, URLs cut, anything shaped like a key masked, at most 300 characters, for every HTTP status. A `403 Forbidden` page from a gateway used to look like a wrong model alias. A 403 whose body is not a provider's JSON error (a gateway, WAF or rate limiter) is now a transient `gateway refused` failure: the model call retries it with its back-off, and a lab run that still ends with it is retried by `mas-lab benchmark runs retry`, not in the process. A 401, or a 403 with a provider reason, stays final.
- **Behaviour change:** tool calls a model writes as text used to be read from every reply, always. A final answer that quoted `get_metrics(service=api)` on its own line was run as a tool call and the answer was lost. They are now read only when the model row asks: `spec.models[].tool_call_recovery: true` or a list of heuristics (`call_markup`, `bare_calls`, `multiline_bare_calls`, `xml_named_calls`, `json_object_calls`, `merged_arg_keys`). A reply with any other text stays an answer, and `bare_calls` only accepts names of the agent's own tools. New: `json_object_calls` reads a whole JSON reply naming a known tool.
- A `target.kind: Agent` overlay whose `spec.overrides` selects an agent (`.mas.agent[db].spec...`) is refused unless that agent is the overlay's `target.name`. With no `target.name` the override was applied to every agent of the MAS. `.mas.agent[*]` still applies to all of them.
- **Removed:** the `streams/` folder of the run cache and the `traces.streams` setting in `config.yaml`. It was a second copy of every run's events (frames with an offset and a rolling digest) that nothing read; live readers never used the file. The live feed is the in-process channel the runtime fills while a run executes (offset and digest are computed there, not stored), and a run that is replayed from the cache is pushed onto the same channel from its own `events.jsonl`. `LogChannel` and `CompositeChannel` are gone, `make_channel()` and `install_channel()` take no arguments, and `mas-lab trace compress` only looks at `events.jsonl`. Old `streams/` folders can be deleted; a leftover `traces.streams` key is ignored.
- Trace files are much smaller. `events.jsonl` is zstd by default (`traces.compression: none` and `traces.level` in `config.yaml` change it; the file keeps its name, readers tell the form by its first bytes, so old plain caches open as before and cache keys do not change). A large value (a prompt, a message, a state's content) is written once and later records point to it, and a prompt that only grew is written as the old prompt plus the new messages, so a run's size follows its content, not the prompt re-sent at every call. Read these files with `mas.runtime.trace_io` (`open_trace`, `read_events`, `read_trace_text`); a plain `open()` on a new file sees compressed bytes and references. `mas-ctl trace dump FILE` prints a stored trace as the plain JSONL that was written, to pipe into grep or jq without keeping it on disk. `mas-ctl trace dump -f FILE` (also `mas-lab trace dump`) follows a file a run is still writing. **Breaking:** a plain `open()` of `events.jsonl` no longer works; use `mas.runtime.trace_io`, or set `traces: {compression: none}` in `config.yaml` for plain files (that writes the old format: plain lines, every value in full). New `mas-lab trace compress PATH...` compresses existing caches and results folders in place, file by file, verified, safe to repeat. New runtime dependency: `zstandard`.
- `EvalContract.replay_jsonl` (and so `mas-lab eval-output`) reads compressed trace files, not only plain ones.
- `mas-ctl verify` prints a report: the grade and score, the properties by severity, class and tier, and each violated property (most severe first) with its invariant ids, statement and plugin. `--details` adds every invariant's message, `--trace` the failing trace of each violation (`--trace-dir DIR` also writes a design pattern's runs there as JSON); the short report says to re-run with `--trace`. `--json` carries the same data. New invariant KT-12 checks that a skill's `allowed-tools` is enforced (skipped when no governance plugin for it is registered). The catalogue's unquoted statements that a comma cut short are quoted, and a test fails on an unknown or null key.
- `mas-ctl verify SPEC` says what is guaranteed about an agent spec, from the certificates of the plugins it names: guaranteed, violated, or unknown with the reason (no certificate, stale, no contract for that kind); `--run` checks and keeps the missing ones, `--strict` fails on unknown ones. `mas-ctl verify --plugin KIND TARGET --certify` keeps a certificate, which goes stale when the plugin, the kernel code its contract exercises or the checks change. A catalogue (`contracts.yaml`) lists each kind's properties and the invariants that check them, so a report says which properties are guaranteed, violated, not checked or a known gap, and which plugin kinds have no contract yet; a certificate carries the plugin's name, URN, package, version, hashes and a `sha256:` id (`mas-ctl plugin certificates` lists them, `verify --complete` fails on gaps). Every plugin category of the registry has a kit in the testkit, 48 kinds in all (design patterns, system plugins, the timer, receive APIs, governance, context managers, assemblers, summarizers, memory, tool providers, secret stores, agent links, send and expose APIs, HITL, LLM providers, call layers, checkpoint stores, observability, skills, identity schemes, and the lab's schedulers, admission, eval metrics, selectors, generators, retriers, executors, codecs, steps and artifacts), each with a broken plugin per invariant, a check that the plugin keeps no state outside its snapshot, and the properties and known gaps it is tied to in the catalogue. `task certify-all` (and the `Plugin certificates` workflow) certifies every registered plugin on any change and fails on any violated invariant and on a plugin the kit cannot build (there is no list of tolerated failures); a release ships the certificates in `mas-ctl`. `verify` shows only violations and totals by default (`--gaps` lists what is not checked, by kind of gap; `-v` lists every guarantee; `--require NAME` fails unless a guarantee holds everywhere it applies). [Verify a spec](docs/references/verify.md).
- Added: the `budget` governance plugin now enforces `max_tokens` and `max_cost_usd` (tokens and dollars the model calls reported, kept in the kernel accounting map; cost needs a known model price, and a `max_cost_usd` with an unpriced call refuses with a reason that says so), and `max_session_s`, a wall-clock limit of the whole session that ends the run with the typed reason `session-limit:time`. All are unset (no limit) by default; a breach is a governance `TERMINATE` whose reason holds counts only, never arguments. The Agent `spec.control.budget` keys stay unread.
- Added: a local tool's `timeout_seconds` (`kind: Tool`, or the tool's `get_timeout_seconds()`) and the RuntimeEngine `engine.timeout` are enforced: a tool call past `engine.timeout` is cancelled (a tool's own `timeout_seconds` is enforced only with `engine.enforce_tool_timeouts: true`; a `TimeoutError` the tool raises itself stays its own error) and answered with an error result row (`tool 'x' timed out after N s`, failure code `TOOL_TIMEOUT`). A `kind: Tool` without `timeout_seconds` no longer advertises a default of 30 and has no limit.
- Added: a run records its resource use when `MAS_SYS_STATS=1` is set. At the end of such a run the observability sinks get a `sys_stats` record with `stats.rss_peak_mb`, `cpu_s` (the lab process) and `children_rss_peak_mb`, `children_cpu_s` (the child processes it started, such as skill script subprocesses), read from the OS with `resource` (nothing to install; empty on Windows). `mas-lab telemetry show` prints the maximum of each under "Resources". The `sys_stats` kind the lab steps read was never emitted before.
- Added: the governance plugin `resource_limit` (Control `spec.governance`; no limit unless a field is set): `max_rss_mb` and `max_cpu_s` stop the run with `TERMINATE` and the typed reason `resource-limit:rss` or `resource-limit:cpu`; `tool_max_cpu_s` and `tool_max_memory_mb` lower the `setrlimit` limits of skill script subprocesses (60 s, 512 MB), never raise them.
- Added: `traces.max_bytes` in `config.yaml` (and `max_bytes` on a native observability sink) caps a run's trace file on disk. Past it the file gets one `trace_truncated` record (`reason: trace_max_bytes`) and no more; unset, there is no cap.
- Added: the `confined` execute sandbox (`spec.execute_sandbox: confined`): the tool body runs in a child process that the OS stops from writing outside the sandbox root (macOS Seatbelt, Linux Landlock; `confines_writes = True`), and the session fails to start where there is no backend instead of running unconfined. Reads and network are not confined; the body's in-memory changes are not seen by the host. Not in the `hardened` overlay.
- Added: the agent key `spec.execute_sandbox` (a plugin name or `{plugin, root}`) selects the `execute_sandbox` plugin that runs tool bodies; before, no manifest key could.
- Docs: `docs/references/hardening.md` is now "Hardening for production": a table of every hardening lever (what it protects against, how to turn it on, its default) and a "Resource limits" section (how to measure a run, the recipe, and the gaps that remain: limits are checked between calls, tool isolation is write confinement only, the token limit sees only reported usage).
- Changed: a project is a lab, the directory with `config.yaml`; MAS Lab no longer uses `.git` anywhere (not as a project-root marker, a walk boundary or a skip-list entry). Config, library and dotenv walks stop at the marker directory or at your home directory (a `config.yaml` in or above `$HOME` is never read as a project config), the dotenv file is the lab root's `.env`, and scans skip every hidden directory. [Configuration discovery](docs/user-config.md).
- `mas-ctl verify --plugin design_pattern TARGET` checks a design pattern (a registered name, `module:Class` or `file.py:Class`) against 35 invariants and exits 1 when one fails; `--trace-dir DIR` writes each run as JSON. The checks are `mas.testkit.contracts.design_pattern` (a pytest mixin, `DesignPatternConformance`, and the same checks for `python -m mas.testkit.validate` and `mas-testkit`). They drive the pattern through the real kernel in well-behaved worlds (holds, blocks, errors, steers, pauses, parallel batches) and hostile ones (a model that always asks for a tool, a provider that never recovers, random malformed replies): determinism, also across hash seeds; no state outside the checkpointed state, in the instance or in module variables; restore after any step; no wall clock or randomness; no write to a kernel-owned field; every call judged by governance and registered as a wait; turns independent; stale and duplicate returns ignored; every step allowed by the scheduler model and, for `react`, `single_pass` and `cot`, by their reference schedule; termination under the dispatch ceiling; the timers it arms (`timer_set`, `timer_cancel`) and the timer messages it receives. [Validate a design pattern](docs/references/design-patterns-validate.md).
- Fixed: after the dispatch ceiling (`max_auto_steps`) ran out the kernel stayed in `AWAITING_INGRESS` waiting for calls nobody answers and ignored every later input; the driver now ends the turn in the kernel (`RuntimeKernel.abandon_turn`). A design pattern refuses params it cannot run with when the kernel is configured (`DesignPatternPlugin.validate_params`, implemented for the deterministic patterns: unknown params, a role that names no peer, an unknown placeholder), not as a `PLUGIN_ERROR` on the first message; **a manifest with such params now fails when the agent starts**. A child pattern or region of a `state_machine` read the wall clock on its own; it now shares its parent's `_clock`.
- Fixed: a design pattern configured with a param it does not read (react, cot, introspection, plan_execute, single_pass, tree_of_thoughts, state_machine, moderated_rounds) is refused when the agent is configured, as the deterministic patterns already were.
- Fixed: the `stack` context manager's `max_messages` cap keeps whole user turns (a turn that does not fit is dropped whole), and the summarising manager trims the oldest verbatim turns, with a warning, when the history still exceeds a real token budget.
- Fixed: the assembled request no longer shares message objects with the committed history.
- Fixed: a failing emitter in the native observability plugin no longer stops the other emitters or the live stream, and records with non-string keys or cycles are written as plain data.
- Fixed: a resend with the same message id on `local-group` is answered once, not delivered again.
- Fixed: `send`, `send_to` and `delegate_to` refuse an address the entry's `peers` or `groups` leave out, and `send` ignores `end` when the tool does not declare it.
- Fixed: a checkpoint save that fails halfway no longer corrupts the previous checkpoint of the same label; it writes to a temp file and replaces it.
- Fixed: the file secret store refuses secret names and keys that point outside its directory.
- Fixed: progress updates sent to the user carry a deep copy of their metadata, so later changes by the sender no longer alter what was delivered.
- Fixed: the MCP transport classifier ignores `initialize` spans from other libraries instead of emitting a session event for them.
- Fixed: `turn_end` `max_s` rejects nan and infinity instead of silently never stopping the request.
- Fixed: the events and OTel traces filesystem codecs refuse file names that leave their store, and a failed write no longer replaces or truncates the earlier file.
- Fixed: the retrier caps any wait at 24 hours, including a huge retry-after hint, and rejects a nan or infinite `backoff_s`.
- Fixed: the native executor returns text output when the runner gives `content: None`, and names the exception type when an error has no message.
- Fixed: the native executor turns a runner result that is not a mapping (nothing, text, a list) into an error result instead of raising; the `diff_trajectories` step refuses a config without `baseline_dir` and `candidate_dir` (it used to compare the current folder, and its result named its output file with a field that does not exist).
- Fixed: malformed `coupled` and `one_factor` designs (wrong types) are refused with a clear `ValueError` at config load instead of a `TypeError` during generation.
- Fixed: a lab artifact (chat, dataframe, environment, metrics, plot, run_info, series, topology, trace) keeps its own copy of its records, so editing a record after appending it, or one it returned, no longer changes the artifact or its digest.
- Fixed: the OTLP traces codec raises an error when the collector refuses a push (an error status) or is unreachable, instead of logging it and reporting success, so spans are no longer lost silently.
- Fixed: the deprecated `cache` LLM provider keeps the finish reason of the first answer and returns it on a cache hit.
- Fixed: a skill script name that points outside the skill (relative or absolute) is refused, and a skill file that is a link to a file outside the skill is no longer read, in the native, ADK and LangChain skill backends; reading a skill file or running a skill script with a very long name or a NUL in it returns an error instead of crashing; a skill description with line breaks can no longer forge a catalog entry.
- Added: the opt-in governance plugin `gov_skill_allowed_tools` enforces a skill's `allowed-tools` list as a restriction while the skill is active. The agentskills.io spec defines the field as a list of pre-approved tools (a permission grant), so this is a stricter reading; permissive mode (the default) still treats it as informational and refuses nothing. `with-hardened` turns it on: it lists the plugin as an `optional: true` row, by id only, so `--flavour prod-hardened` enables it when `library-skills` is installed and skips it with no error and no notice when it is not; the default is unchanged. A plugin row of a Control (`spec.governance`, `spec.observability`) may now set `optional: true`: it is skipped when no installed library provides the plugin; without it an unknown plugin is still refused. Name the plugin in `spec.governance` (`enabled: false` switches it off) and a tool call outside the union of the active skills' lists, plus the skill tools, is refused with an error that names the skill and its allowed tools; a skill with no list restricts nothing and unloading a skill lifts its part. [Skills guide](library-skills/docs/user-guide.md#restricting-tools-with-allowed-tools).
- Fixed: an abort leaves no tool call without a result: the calls it interrupts, a result held for a human answer and a call held before it ran get the same error row ("outcome unknown") a pause writes, so traces and snapshots hold a valid transcript.
- Fixed: cancelling a timer while it fires no longer reports success when its message is still delivered: `cancel_timer` returns False for a timer already firing and True only when nothing will arrive.
- Fixed: a human answer for a request id nobody asked about is logged as a warning that names the id (running or paused) instead of vanishing silently; no state changes.
- Fixed: while a session is paused, a block given after a skip for the same request now wins (the stricter answer wins: block over skip over approval, in either order).
- Fixed: rewriting a key in semantic memory moves its version on.
- Fixed: concurrent calls in the `workdir` sandbox no longer interfere with each other's working directory.
- Removed: the `git_worktree` related-state plugin (MAS Lab does not use git); related state is saved with `copy_dir`.
- Fixed: a copy-directory restore ignores a reference it did not make instead of copying from a decoy folder or the whole cache.
- Fixed: a failed restore of the `copy_dir` related state leaves the workspace as it was or as saved (the saved files are written beside it and swapped in, with the old ones moved back on a failure), and a second restore finishes the job.
- Fixed: an artefact identity (`artefact_uri`) refuses a coordinate with `/`, `#` or a backslash (or a dot segment) and a name with `#`, which would read back as other fields.
- Fixed: the `workdir` execute sandbox now says it does not confine writes (`confines_writes = False`; it only sets the working directory and environment, and a body can write by an absolute path or `..`); the kit holds only a sandbox that declares `confines_writes = True` to the rule.
- Fixed: a skill description longer than 1024 characters is cut with an ellipsis in the skill catalog.
- Fixed: the output of a skill script (every skill backend) is cut at 1 MiB per stream with a marker, read in chunks so it never fills memory; a script stopped at its timeout is stopped with the processes it started.
- Fixed: a skill body or file given to the model (`activate_skill`, `read_skill_file`) is cut at 200,000 characters with a marker.
- Fixed: the summary call sees the name and a short rendering of the arguments of each tool call in the history, not a bare role line.
- Fixed: the MCP tools-discovered event no longer declares an `agent_id` to `agent.name` rename that never applied (the agent name is unchanged).
- Fixed: the context assembler reports the messages the context manager dropped to fit the window, on every assembly of the session.
- Fixed: the message-graph plot (`mas.lab.plots.message_graph`) raised `NameError` on its layout constants (a star import left out the underscore names); it draws again.
- Fixed: the `plotnine` step no longer overwrites `self.config`.
- Fixed: the `serialize` step writes a list through a codec that has no `encode_iter` (it used to fail on one).
- Fixed: golden and parity comparisons leave out `sys_stats` records (peak memory and CPU time are the machine, not the run).
- Fixed: the benchmark runner reads an item's category from `item.metadata.get('category')` (`DatasetItem` has no `category` attribute).
- Changed: `mas_lab_commit` and `framework_commit` (the benchmark metadata and the `ctl` run record) are a content hash of the source, not a git commit.
- Fixed: `plan_execute` plans again when a steer reaches it from idle, as a new turn does.
- Fixed: an inbox insert with a position past the end of a queue that has since drained goes to the tail instead of failing.
- Fixed: `fault_inject` errors and an `llm_cache` miss with `raise_on_miss` carry a failure class and code (`TRANSIENT` for 429 and 5xx, else `APPLICATION`, with the code; `FATAL` `CACHE_MISS`), so the retrier and the run report classify them.
- Fixed: the A2A link declares its capabilities (unicast only) and that it carries no sender.
- Fixed: the Neo4j store refuses a node property it cannot keep (neither scalar nor JSON, or damaged on read) instead of dropping it, and a Cypher pattern for an edge with no label was malformed (`{{id: ...}}`).
- Fixed: the native OTel sink converts one event at a time, keeps one transform context per agent (events of another agent no longer share its call state), and writes records with non-string keys or cycles as plain data.
- Added: `certify-all --jobs N` (Taskfile `JOBS=N`) certifies N plugin kinds at once; the CI testkit job runs the testkit's own tests, and the Taskfile `testkit` task takes `TESTS='paths'`.
- Changed: the library ancestor walk stops at a `.lab` directory.
- Every request reaches an agent through its inbox: the A2A listener of `mas-ctl serve`, `chat`, `tui` and `run-mas`, A2A over a stack, and a benchmark run (`LoopInbox`). An A2A `contextId` is the MAS context id everywhere and is put behind its authenticated caller once (`conversation_id(caller_owner(caller), contextId)`, replacing `session_key`); a `contextId` that looks like such an id is refused from a caller with no name. Agent-expose handlers take `context_id` (was `session_id`); `LoopTask` has `context_id` and `turn_id` (was `session_id`, `task_id`), and the stdio harness request carries both the new and the old names. The request trace id is on native observability records (`trace_id`) and telemetry spans (`mas.trace_id`); a turn started by a message has that message's id. One `interval_call_id` and one `InfraChainContext` (`correlation_id` is the operation number). `conversation_ids` is `hosted_agent_ids`.
- No output cap is invented any more. The `llm_provider` call contract and the deprecated `cache` provider defaulted `max_tokens` to 2000, so a call that set none was cut at 2000 tokens (agents ended with no answer). The default is now unset: the provider's server default applies, as documented. A cap comes only from `spec.models[].max_tokens` (and its overlays and `--max-tokens`), infra `spec.models.generation`, or the model catalog; infra `generation.max_output_tokens` still bounds all of them, which is how a hardened profile restricts it. Anthropic keeps its required cap (8192 when none is set). **A recorded response of the deprecated `cache` provider keyed with `max_tokens=2000` for a call that set none misses once.**
- `mas-lab benchmark clean` and the stale-scenario cleanup remove a run-cache entry only when no results folder in the workspace (siblings, the labs and runs roots) still points at it, by a `.run_ref` file or a `traces` symlink; a shared entry stays. `benchmark clean` decides this before it deletes the run folders (it used to read the references after deleting them, so it never pruned an entry, while `--dry-run` listed it).
- **Removed:** the benchmark id (the uuid and its 8-character short id), the `last-run.json` pointer and the `last` / `latest` aliases. A benchmark is named by its run folder: its folder name under the labs root (the experiment name), or the path of the run folder. **Breaking:** `mas-lab benchmark show|analyze|export|update|rename|step list|step show|step restart|artifact list` take the run folder name or path (the argument is now `RUN`, no longer `BENCHMARK_ID`), so a run written anywhere can be reached; `mas-lab benchmark run --benchmark-id` is now `--run RUN`; the controller API field `benchmark_id` (benchmark analyze and export requests, the download query) is now `run`; `metadata.yaml`, `state.json` and the export `MANIFEST.json` no longer hold `benchmark_id` or `short_id` (old files that still have the key load fine, it is ignored); `benchmark list`, `show`, `export` and `import` print the run folder name instead of the id, `benchmark export` writes `<run folder name>.tar.gz` by default, and `benchmark publish-hf` defaults to `benchmarks/<experiment>/<run folder name>/bundle.tar.gz`; `BenchmarkMetadata.benchmark_id` and `short_id`, `EnhancedBenchmarkState.benchmark_id`, `BenchmarkRunInfo.benchmark_id` and `short_id`, `BenchmarkRunManager.create_run` and `benchmark_id` of `run_benchmark_sync` are removed. Nothing is written to `$XDG_STATE_HOME/mas/last-run.json` any more; delete the file.
- A model the catalog does not list and the spec gives no `context_window` for gets the 128,000-token fallback with one WARNING per model (it was INFO, hidden unless `-v`). A request whose newest messages alone do not fit the window (a large file read returned by a tool) now fails the model call with `ContextTrimmedError` that names what is too big, instead of being sent for the provider to refuse. New `trimmer.on_trim: error` under `spec.context_manager.params`: a request that would drop the oldest messages fails the call instead; the default `warn` is unchanged and `mas-ctl compile` writes it into `trimmer`.
- A run-cache entry counts the run folders that use it. Each run folder that points at an entry is one ref, a file in `<entry>/refs/`, written on a live run and on a hit; a ref whose run folder is gone, or points at another entry, is dead and deleted when read. An entry is removed only with no live ref left, and a frozen run is a ref of kind `frozen`. `benchmark clean`, the stale-scenario clean, `--force`, `step restart`, `runs merge`, the UI experiment delete and `freeze`/`unfreeze` all use the refs. `benchmark clean` now removes an entry once its last run folder is cleaned (it removed none: it looked for the refs after deleting them). The UI experiment delete removes only the entries no other results folder uses (it emptied the whole trace cache). `run_info.json` drops `source`. An exported bundle leaves the refs out, and an import writes refs for the run folders it brings. Run folders written before get their ref at their next `benchmark run`.
- A run-cache entry records the MAS Lab build that wrote it: `mas_lab_version` (the installed package version) and `mas_lab_commit` (the build hash: a short content hash of the `mas.lab` and `mas.runtime` source, no git involved) in its `run.json`. It is a record only: an entry is reused whatever built it, and `mas-lab benchmark show` prints the builds of a results folder so a bug found later can be traced to the entries it touched.
- Docs: [How the run cache works](docs/references/run-cache.md): the two caches, what the run hash covers and what it does not, cache policies, force and freeze, refs and cleaning, where the files live, a failed run, troubleshooting.
- `mas-lab benchmark freeze RESULTS_DIR` keeps the runs of a results folder as the good ones (`unfreeze` undoes it). Each run folder that finished `ok` is frozen: its run-cache entry gets a ref of kind `frozen`, so the entry is never emptied. `benchmark run` keeps a frozen run as a hit even with `--force` or a changed run hash and writes nothing in it; an entry a frozen run holds is reused. `--force`, `benchmark clean`, the stale-scenario clean, `benchmark runs merge` and `benchmark step restart` leave frozen runs and their entries in place. `benchmark step restart` now deletes the run's cache entry too, so the run really runs again. A frozen run is never silent: every `benchmark run` that meets one logs a warning with the count and the first runs, and `benchmark show` prints one, because a frozen run can skew results if you forget it.
- The run hash of `mas-lab benchmark run` covers what a run executes. It is computed over the compiled Agent or MAS (each compiled agent, the output of `mas-ctl compile`) with the run overrides, emulation, model seed, experiment models and the checkpoint the run loads, plus the skills and plugins the manifests name: a versioned one by name and version, an unversioned one by the content of its files. Before, a changed plugin's code, a skill's text, a `.mas`/`.agent` override, the seed or a compiled field the loaded config left out (for example `spec.memory`) replayed the old entry. **Every run hash changes once, so existing run-cache entries miss once and run again**; inputs that do not change keep their hash after that.
- A run-cache entry says what was run, and the run folder says who used it. The entry's `run.json` holds the inputs, model, seed, and the MAS app, manifest and overlay, written when the run starts. `run_info.json` is now a file of the run folder (it was a link into the shared entry, so a second experiment that reused the entry showed the first experiment's name, scenario and run): experiment, scenario, item, run index, `source` (`live` or `cached`), `status`, `elapsed_ms` and `recorded_at`. `mas-lab benchmark follow` counts `ok` and `error` runs from it again. Entries written before keep their old `run_info.json`; nothing reads it.
- `mas-lab benchmark run` treats a run-cache entry as one unit. A forced rerun (`--force`) or a run with the run cache disabled deletes the old entry when the run starts, and the entry then holds only what this run produced, a failed run included. Before, such a rerun wrote new events beside the first run's `result.json`, so the status, output and time in the results folder described another run. A cache hit writes nothing in the entry. Two runs with the same hash in one batch no longer share a folder at once: the second waits and reuses the entry the first built.
- `emulation.runtime.cache` accepts `content-addressed`, `disabled` and `forced` only; any other value (a typo such as `disable`) is refused with the list of allowed values (it used to enable the cache silently). `disabled` reads and writes no entry of the shared run cache: the run's files stay under `<results>/.uncached/`.
- `mas-ctl compile` writes, in each model row that names a concrete model, the limits a run resolves for it: `context_window` (when known), `max_tokens` / `max_completion_tokens` (when a cap is set) and `on_truncation`, taken from the infra `generation` block, then the model catalog. A value you wrote is kept; `model: any` rows and an unknown window are left out; the environment is never read. The answer reserve of the trimmer (`trimmer.reserve_tokens`) is now the cap when one is set, else the model's maximum output from the catalog (it was a fixed 2,000), else 2,000; it is a reserve, never sent to the provider.
- A turn that passed its token (a `send` that ends it) makes no more model or tool calls: the loop of every design pattern (not only `react`) ends at the send as a normal stop; the kernel checks it once, from the turn's activation state (idle once its token passed). What fails after the termination (an empty last reply, a refused second send) is recorded as `turn_end.after_end` and no longer fails the turn, so the run goes on (it ended as 'this turn already ended').
- A lab run fails when a user was told that a turn failed (an agent's `turn_end` `error` action that answers the user, such as `db failed: agent 'db' turn failed: LLM completion truncated ...`). It used to be `ok` with the failure text as its answer. A request at its bound is how a ring ends and stays `ok`: its error message carries `x-mas-turn-bound` beside `x-mas-turn-error`. A send to a user from a failed turn is marked in the run's user mailbox (`failures`).
- One state per agent slot (agent, session, context id) says who is active: `idle` (the inbox queues, nothing runs), `active`, `waiting` (a delegation's answer is open). It replaces the separate busy count and delegation-wait count of the inbox.
- The turn events of the inbox (`turn_end`, `turn_end.skipped`, `turn_end.after_end`) carry the request's trace id and the slot's context id beside the turn id. The turn event also names the hop: the A2A task id when the transport gave one, else the turn id. An A2A transport event of a delegation carries the task id and the activation its task state stands for (`working` waiting, `completed` active, `input-required` hold, `failed` failed), and the request's trace id goes on the A2A wire. `turn_end` takes two optional params, `max_delegations` and `max_depth`, that refuse a delegation past a fan-out or a depth (none by default). A new reference page, `docs/references/ids.md`, says what each id (session, context, trace, turn, message, A2A task) is, where it is made, what state it holds and how it travels.
- A message to an agent that is busy with its own user turn waits in its queue and runs after that turn (its worker runs it, or, for `on-delegation`, the turn's own thread). It used to start a second turn on the busy agent, which answered nothing, and the sender read `[send] agent 'sre' failed: ... Agent returned no answer` (mesh arms where a peer informs the entry agent).
- A lab run that reaches its `executor.timeout` is cancelled: its running turn, its inbox turns and its model calls stop, and no more events are written. The run thread used to go on after the timeout was reported, writing events and spending model calls for minutes.
- The trace end event of a run (`mas_call_end`) carries the real outcome (`success`, `error`, `timeout`) and the error, not always `success`. The executor computes the attempt deadline once, hands it to the runner and waits a short grace past it, so the runner reports its own timeout error instead of being abandoned mid-unwind.
- A lab run's `elapsed_ms` (in `result.json` and `results.csv`) is measured from the run's start: it no longer counts the time the run waited for a free slot (`schedule.parallel_scenarios`), which made runs that waited report up to 1850 s.
- The wait for a run's inboxes to empty is configurable: `executor.drain_timeout` in an experiment (default: `executor.timeout`) and `mas_ctl.drain_timeout` in `config.yaml` for `run-mas` (default 120 s). The same time bounds a request waiting for a busy agent's turn. One inbox may use all of it: the fixed 30 s per agent is gone, so a turn longer than 30 s no longer fails the run with `inbox did not drain`.
- A plugin card can say which plugins of another type it needs on the same agent: `needs: {system_plugin: [timer], receive_api: [inbox, hybrid]}` for a design pattern that arms timers. `mas-ctl validate` and the run load refuse an agent that does not meet it, and chat, tui and serve refuse the agent (they give it no inbox); the error names the agent, the pattern and what is missing. A `hybrid` receive API with a filter now delivers a message the agent sent to itself (a timer), which sat in the queue until the run failed to drain.
- Timers are events: the `timer` system plugin (`timer_set`, `timer_cancel`) arms several named timers per agent; when one is due the agent's inbox gets a message from the agent to itself whose text is the timer's id, like any external event. A design pattern uses it as a tool call (its card says `needs: {system_plugin: [timer]}`), and an agent lists `timer` in `spec.system_plugins` to give the tools to its model (`max_timers`, `max_after_s`). The run waits for a pending timer and the checkpoint keeps its due time. See `docs/design/timer-events.md`.
- A lab batch no longer imports the plugins of every scenario in its own process: it imports what its pipeline and flavour name, and each run imports what its own spec names when it starts, in its thread, spawn worker or host. A star scenario's run no longer tries to import the plugins of the CONCORD scenarios of the same experiment (and no longer warns when their library is not installed).
- A batch refuses, before its first run, a scenario that names a plugin whose library is not installed (one error listing scenario, plugin and missing module; nothing is imported to find out). Free text, tags and ids are not read as plugin names. The executor docs now say where a run may live (shared process or process per run) and what it may rely on.
- The line a lab batch prints when a run ends says how many of the planned runs have ended (`[3/17]`).
- An agent whose last model reply is empty (for example cut at the token limit) ends its turn with `finish_reason: error` and "The agent ended without a text answer". It used to return its last tool output as the answer (for a delegated agent, a role's confidential file reached the delegator). A tool result is never returned as the final answer of a `react` turn. In an inbox the turn counts as failed, so the agent's `turn_end` `error` decision applies.
- A send can name a service of the receiving node, like a port (`send(to, message, service=...)`; none means the default service, the agent, as before). An A2A link maps a service name to a media type (`A2AAgentComm(services={name: media_type})`), a link that cannot carry the service refuses it before the send, and an A2A listener serves protocol media types next to plain text (`A2AExposure(protocols={media_type: handler})`: no agent turn, the reply carries the same type, the agent card lists the types, a message that mixes plain and protocol parts is not run).
- `mas-ctl run-mas` exits 1 when every delegation of the run failed and none succeeded (exit-code change: it exited 0 and reported the trace as successful). A run where at least one delegation worked still exits 0.
- `mas-lab benchmark run` reads the kind of an agent file from disk, so tutorial 3's experiment runs (it was refused as `kind '(missing)'` beside a `mas.yaml`).
- The skill tools no longer show the host path of a skill to the model: `activate_skill` drops the `Skill directory: ...` line from its text and the `base_dir` field, `list_skill_files` drops `base_dir`, and the file errors of the native backend give the system reason (`Permission denied`) without the file name. A skill is addressed by its name and its files by the relative paths in `<skill_resources>` (`read_skill_file`, `run_skill_script`). **The prompt text changes, so response-cache entries recorded before this change miss once and are recorded again**; the cache key no longer differs per machine. In `run_skill_script` with `command`, an argument that is exactly a path from `<skill_resources>` (`references/rules.md`) is replaced by the real file path before the command runs; other arguments are passed as written. Every error the skill tools return holds the system reason only (`Permission denied`), for every backend (native, LangChain, ADK): a file name added by the system is dropped, and a LangChain backend read error is logged at debug, not returned. Not covered, on purpose: what a script or command prints (stdout, stderr, a traceback). That is the script author's own output, and MAS Lab does not rewrite it. Scripts get the real path in `MAS_SKILL_DIR` because they need it; none of the skills and scripts shipped with MAS Lab prints it, and a script that prints it shows it to the model.
- Release checks: every command and flag in the docs must exist, and the docs never pin a version or a commit (`docs/references/release-checks.md`).
- A run logs the host each LLM leaf sends its requests to. `benchmark run` asks before starting more than 500 executions (`--yes` skips the question).
- `mas-ctl run-mas` exits 1 when every delegation of the run failed and none succeeded; it exited 0 and reported the trace as successful.
- `mas-lab benchmark run` finds the kind of an agent file on disk, so tutorial 3's experiment runs (it was refused as `kind '(missing)'` beside a `mas.yaml`). `--dry-run` ends with `✗ Configuration refused` and exit 1 when the run would refuse the manifest or the plan, and prints a lower bound on model calls.
- A benchmark scenario that names a deprecated design-pattern alias (`reflection`) runs: the kernel resolves the alias as the manifest loader does.
- `mas-lab benchmark run --dry-run` ends with `Configuration refused` and exit 1 when the run would refuse the manifest or the plan, and prints a lower bound on model calls.
- `mas-lab benchmark run` asks before a live run of more than 500 executions, at a terminal only, counted from the run's own options (`--yes` skips; the sample lab, 1250 executions, asks).
- `mas-ctl chat --save-checkpoint` saves to `--checkpoint-dir` (default `.mas/checkpoints`) without a `checkpoint:` policy; `--checkpoint-dir` alone turns on disk checkpoints.
- Checkpoints are validated as the store writes them (tuples are arrays); `--no-validate` builds the store without the check.
- A missing secret ends a `mas-ctl` or `mas-lab` command with one `Error: secret ... is missing` line and exit 1, without a traceback.
- A run logs (INFO, shown with `-v`) the host each LLM leaf sends its requests to.
- The `mas-lab-component-core` wheel holds `templates/init/config.yaml` (a `.gitignore` rule left it out, so `mas-lab init` failed on an installed wheel).
- Docs: the sample lab's size, tutorial 5's `asend_message` call, the gateway key (store it as `gateway`, never as `openai`), and `docs/references/release-checks.md`.
- Tests: the documented first run, tutorials 3 and 11, the dry-run, the size question, every documented command and flag, and the wheel of every package. Guards for behaviour that was already correct (gateway key routing, `openai` default, `llm-proxy` ref, `docker/.env.example`) are listed as guards, not fixes, in `docs/references/release-checks.md`.
- Context that is dropped is reported. When the token budget drops messages, the assembler logs one warning with the count, the budget and the window, and logs again only when more is dropped than it last said. The numbers are also in `context_usage.trimmed` of the context event (`dropped_messages`, `budget_tokens`, `window_tokens`, `token_scale`); it is empty when nothing was dropped. A `max_messages` cap that evicts history warns once per agent session (then logs at debug).
- The token budget is corrected by what the provider counted. After each call the engine keeps, per model, the provider's prompt token count divided by its own estimate (clamped to 0.25..4, `ctx.token_scales`); the next trim divides its budget by it. The trim and the engine now use one estimator. The first call of a model is not corrected.
- A tool call cut off by the token limit (`finish_reason: length`) is never run. It used to run with null or partial arguments. Unless `on_truncation: ignore`, the model call now fails with an error saying so, and none of the tool calls of that reply runs, complete ones included. `warn` (the default) and `error` both fail this case (the cut text-only reply still only warns under `warn`); `escalate` retries with a larger limit first and fails when the retries are used up; `ignore` keeps the old behaviour.
- `mas-ctl chat --save-checkpoint` saves to `--checkpoint-dir` (default `.mas/checkpoints`) without a `checkpoint:` policy; checkpoints are validated as written (tuples are arrays), and `--no-validate` skips that check.
- A missing secret ends a `mas-ctl` command with `error: secret … is missing` and exit 1, without a traceback.
- Docs: the sample lab's size (1250 executions), tutorial 5's `asend_message` call, and the gateway key (store it as `gateway`, never as `openai`). Tests run the documented first run, tutorials 3 and 11, and build every package's wheel.
- Files a lab run writes carry no host path or user name, and nothing is left as an exception. `metadata.yaml` stores the run's own paths (`run_dir`, `results_file`, `plots_dir`) relative to the run folder and `experiment_yaml_path` relative to the workspace, and reads them back; `run_info.json` records `mas_ref` and `overlay_ref` relative to the workspace, as `~/...` under the home folder, else as `name#hash` (one name in two folders stays two values). The `trace_path` column of `results.csv` is relative to the folder of that file; `mas.lab.paths.read_results_rows` and `resolve_trace_path` are the one reader of it (lab steps, `benchmark export`, the tutorial analysis script). `last-run.json` holds the run folder as `recorded_path` spells it (and no longer the experiment file, which nothing read): `benchmark show last` reads it from the workspace you are in, then the labs and runs folders and the current folder; a `-o` folder none of those reach cannot be named without its host path, so it logs a warning and shows the newest listed run. The controller log names paths the same way. The trace links in a run folder are relative, `benchmark export` writes no user or group name into the bundle, and `benchmark import` points `trace_path` and the trace links at the cache it restores into. Pipeline step caches (`.cache/<step>/output.json`) store each file path relative to the output folder and read it back; a cache written with a host path is ignored and the step runs again. An experiment outside the workspace and the home folder has no portable spelling, so the run folder keeps a copy of it (`_repro/source`) and `metadata.yaml` points there; `benchmark import` points a restored run at its own copy the same way. `workspace_relative_path` is unchanged; `mas.lab.paths.recorded_path`, `resolve_recorded_path`, `trace_path_cell`, `resolve_trace_path` and `read_results_rows` are new. `record_last_run` no longer takes `experiment_yaml`.
- A run fails when an agent's inbox turn failed and nothing recovered it. A failed turn of an `inbox` agent (a model call refused, a tool error) used to be one refused message and a `[failed]` notice to the sender, and the run still ended `ok` with the agent's work missing. When the run drains, the inbox now raises `inbox turn of <agent> failed and was not recovered: <error>` unless a later turn of that agent worked (the sender or the agent tried again).
- A refused model call says why: the error of a failed LLM request now carries the reason the server gave (its `error.message`, or the text of the page a gateway in front of it returned), on one line, URLs cut, anything shaped like a key masked, at most 300 characters, for every HTTP status. A `403 Forbidden` page from a gateway used to look like a wrong model alias. A 403 whose body is not a provider's JSON error (a gateway, WAF or rate limiter) is now a transient `gateway refused` failure: the model call retries it with its back-off, and a lab run that still ends with it is retried by the native retrier and by `mas-lab benchmark runs retry`. A 401, or a 403 with a provider reason, stays final.
- `mas-lab serve` and a batch start without importing every plugin and every `mas.runtime` / `mas.ctl` module (about 3,300 modules, 13 s warm, up to 87 s loaded). A run imports, on the starting thread before its threads start, only the plugins its spec names plus the slot defaults (`mas.ctl.run_imports`); `mas.runtime.registry.preload` and `mas.ctl.preload` are removed. A plugin reached later takes the same import lock. The registry no longer imports the `llm_provider` classes at load (the completion-method check runs when a provider is used), and the manifest YAML loader uses PyYAML's C parser when present (same documents, same errors); registry load drops from 0.38 s to 0.14 s. The lab CLI no longer imports opentelemetry at start (the telemetry conversion package imports its SDK names on first use). A control-folder probe file no longer collides between parallel processes (it made parallel tutorial tests flaky).

### Added

- A stream ends with a record whose `complete` is true: the controller publishes `<stream>.sealed` for any `custom.*` or `series.*` stream, not only the built-in ones. `fold_records` in `mas.lab.live_folds` reads a finished stream with the same fold a live view uses.
- `seed:` in an experiment: run `r` calls the model with `seed + r`. Without it no seed is set and earlier cache keys stay valid.
- `mas-ctl run-mas --seed N`: one seed for every model call of a run. It is sent where the provider takes one (OpenAI-style `seed`, Gemini `generationConfig.seed`, Mistral `random_seed`; Anthropic has none) and is part of the LLM cache key.
- A tool can return images: a `media` list in a dict result (`{"media_type": "image/png", "data": "<base64>", "name": "board.png"}`) is written to the media store and reaches the model next to the tool's text. Chat completions send the images in a user message right after the tool messages; Anthropic Messages carry them inside the `tool_result`; Open Responses, Gemini, Vertex and Bedrock refuse them (`ModalityNotSupported`).
- `spec.source.kind: json` reads a dataset from one JSON file holding a list of objects (the shape many benchmarks ship), with the same `map` as `jsonl`.
- A send API entry takes `peers` (the agents it offers, which may be agents that are not peers; absent, the declared peers) and `groups` (`declared`, the default; `all`; or a list). It replaces `to` on `send`, `send_to`, `roster` and `delegate_to` (`reply` keeps `to`). The groups a `count` entry or a topology shape makes are no longer shown to the model unless the entry asks for them. `roster: none` shows no address list.
- An overlay can patch `spec.send_api`: rows merge by `name`, else by `type`.
- Renamed: `send` `roster: none` (list left to a `roster` entry) is now `roster: tool`.
- `result.json` of a lab run records the run's answer as `output` (what `reply` told the user, else the last turn), so a step that reads only the run folder can score it.
- `reply` takes `to: [user]`: it answers the run's user whoever started the turn, so a guest that ends a multi-agent run is not answered to the host.
- `{inbound.text}` and `{inbound.messages}` are defined on a turn the user started (the task, as one message).
- A turn ends when the agent hands its token on, by one termination: a `reply`, a delegation's answer (back to its caller), or a `send` with the end flag (`end: true`, header `x-mas-end`; to an agent or the user, the message may be empty; offered only to an agent with a `turn_end`, so the `send` tool of any other agent is unchanged). A send without the flag only informs; one with the flag that cannot be addressed is refused with its `[send]` error and sends nothing. A second termination in one turn, and any send after it, are refused; a delegated turn cannot end by a send. `send` `mode: pass` sets the flag on every send (a `task` stays a delegation). `reply` always ends the turn.
- `turn_end` plugin slot over one contract (`mas.runtime.boundary.turn_end`): `end(ctx)` returns the call a turn that finished with no termination of its own makes, once, a tool of the agent's send APIs and its arguments, or nothing; `stop` bounds a request and `check` refuses a setting in `mas-ctl validate`. The built-in `default` plugin (used when `type` is left out) returns the call written in its params: `end` (a regular end) and `error` (a failure), each `{call, with}` (for example `{call: send, with: {to: reviewer, end: true}}` or `{call: reply}`). The inbox makes the call through the send tool, as the model's call goes, without offering it to the model; the call must end the turn. A call made for an error carries the header `x-mas-turn-error`; a call that answers the user in a turn the user started is not made (the turn's result is that answer). The call does not pass through kernel governance; everything inside the send tool applies. An agent with a `turn_end` and no receive API of its own gets the `inbox` one, one turn per message. Absent, nothing is sent, as before. A `turn_end` event per turn records `reply`, `send`, `no_send` or `error`.
- Terminations carry the id `turn-end:<trace>:<agent>:<turn>`, kept with the turn counters, request rounds and the time each request has spent at the agent in the inbox checkpoint, so a turn replayed after a restore sends once and counts once against the bound. The sender records its termination when its send succeeds, whatever the transport.
- `max_turns` (an integer of at least 1) and `max_s` bound a request at an agent: past the bound no turn starts there, and that is a failure of the agent that goes the `error` path, with the last message in its text (`round_limit`, `deadline`). A turn started by an error call makes no error call of its own: its failure is raised.
- The user's input runs as a turn of the entry agent's inbox in `mas-ctl run-mas` and `mas-lab benchmark run`, so its turn ends like any other. Its trace id is made from the session, the agent and the user turn number, so a replayed user turn sends nothing twice. A turn that waits for a human makes no turn end call; it ends once the operator's answer carries it on, in its own agent's inbox.
- `spec.turn_end` of an agent: the call a turn that ended nothing itself makes (a failure, or a request past its bound, makes the `error` call; with none it is raised). A `send` with no `to` goes to the agent's one address, so a ring that passes a message round is one topology and the same `turn_end` in each agent. `mas-ctl validate` refuses a call that is not a tool of the agent's send APIs (or `reply`), a `to` that is the agent itself or outside its view, a `send` with no `to` from an agent that reaches several agents, and a cycle with no bound (a named `to` is followed). `reply` is a call a design pattern or a turn end can make even when the model is not offered it. See `docs/design/turn-end-tokens.md`.
- A `state_machine` or `moderated_rounds` agent (and every deterministic pattern) now gets its own protocol lines in the prompt: the registry resolves `<pattern>@v1` for all built-in design patterns, so the `input` and `instructions` of a `react` child state reach the model.
- The pattern of an agent made by `count`, or patched by an overlay, is the one it runs: compose reads the patched agent spec, not the agent file.
- An inbox turn of the entry agent no longer fails in a lab run (no display); the failure no longer comes back to the sender as `[failed]`.
- `mas-ctl run-mas`: a hold in a turn of another agent than the entry reaches the operator, and the answer goes to that agent, which goes on with it (the turn was reported as failed). With no operator (a batch run, `mas-lab benchmark run`), every agent answers a hold as its `hitl_mode` says (refused by default), so its turn ends.
- A lab run's result is what `reply` told the user, in order (as `mas-ctl run-mas` prints it), else the last turn's text.
- A tool with `meta: {model_visible: false}` is not offered to the model; a `state_machine` state still calls it.
- `{inbound.text}` and `{inbound.messages}` in a state machine: the waiting messages of an inbox turn without their peer labels.
- A `ring` topology enters at its first agent.
- A lab run accepts a MAS file under any name (`mas-v2.yaml`): the file's own `kind` decides, as `--dry-run` did.
- Send API and receive API: the two halves of agent communication are plugins with a contract in the runtime (`mas.runtime.boundary.send_api`, `mas.runtime.boundary.receive_api`) and defaults that keep the old behaviour when the key is absent. `spec.communication.send_api` lists what the model gets of `send` (`delegate_to`, one tool per peer, still the default; `send`, one tool for every peer and group), built on the agent's address view; a `send` to an address outside the view is refused. `spec.communication.receive_api` replaces `spec.activation` (type `activation` is now `receive_api`; `ActivationHost` is `ReceiveHost`) and its plugin answers each message with one action: `drop`, `decline`, `queue` (head, tail or index), `start` (optionally in a context found by id), `steer` or `forward`. New receive plugins: `priority` (waiting messages ordered by `x.priority`) and `forward` (a dispatcher without a model). More send APIs: `send_to` (one `send_to_<id>` tool per address) and `roster` (`list_addresses`); every entry takes `to` (addresses or `*` patterns), `send` takes `name` and `roster: none`. A MAS lists send APIs for its agents in `spec.send_api` (rows with `agents`); an agent's own list replaces them, `"$add"` keeps them; a MAS with `topology` defaults to `send` (and `delegate_to` for agents with `delegates_to` links, deprecated). With `keep: true` on the `subagents` plugin, `create_subagent` takes optional `keep`, `name`, `group` and `background` and `stop_subagent` is offered: a kept subagent is an address (`<parent>.<name>`, or a generated id returned in the result) in the view and in a group (the `subagents` plugin's `group`, default `subagents`), is continued by sending to it or its group and ended with `stop_subagent`; a background one returns at once and its answer is published to the parent's inbox. Kept subagent ids are `<parent>-<name>` (no dots: they are tool-name parts) and need the MAS communication stack. A MAS lists receive APIs per agent in `spec.receive_api` (rows with `agents`; the agent's own wins), an overlay agent patch can set `communication` (`send_api`, `receive_api`), and a `full_mesh` with `group: <name>` publishes every agent as one group. `publish` is a send intent, honoured by in-process links and queued by the receiver; `post` is removed (send to the group with intent `publish`). `reply` is a send API (a `reply(message)` tool, needs no peer) that answers the user's mailbox from any turn, also one a message started: `mas-ctl run-mas` prints the answers when the inboxes have emptied; a send to `user` does the same from a design pattern. A `state_machine` reads the message that started its turn as `{inbound.sender}`, `{inbound.intent}`, `{inbound.id}`, `{inbound.channel}`, `{inbound.fields.<name>}`. Ending a kept subagent ends the ones it keeps, and the end of the run ends all of them. A group `task` returns one status per member (reply, dropped, declined, no answer within the policy's `deadline_s`, failed). The tool-call context now reaches the send tool on the engine path, so a group send works there too. Sockets are bound or unbound: `reply` answers the sender of the message that started the turn (a peer over its link, a user of a multiparty channel at `user:<sender>` in the run's mailbox); on a served agent a caller identified by the transport is told what `reply` says to it while the turn runs (an A2A status update on its task; `notify` reaches the handler), a MAS turn that a caller waits for returns it in front of its answer, and other users' replies stay apart (a sender name is always prefixed: `user:bob` is `user:user:bob`); an agent served alone has `reply` without peers and a `send` over one address needs no `to`. `delegate_to` is a plain send API now: its tools are listed from the address view and a call is the `send` call with intent `task`. The runtime helper `openai_delegation_tools` and the old `send(target, message)` call shape are removed (a design pattern sends with `to`). A queued message whose turn fails is reported to its sending agent (an `inform` starting with `[failed]`), receive host decisions are `local` transport events when transport observability is on, and a deterministic pattern with no delegation targets uses the topology's neighbours as participants. The entry agent has its receive API bound (a message sent back to it starts a turn), and `list_addresses` keeps the peer descriptions. Rename `activation:` to `communication: {receive_api: ...}` in agent manifests.
- Declared groups reach the SLIM group control plane: `reconcile` creates the groups a spec declares, invites and removes the difference and closes the dropped ones, idempotently and from the spec alone (a resume re-runs it), through one `GroupControl` interface that `SlimAgentComm` implements (it gains `channels()`). Two backends: `mas-slim group-config` writes the Channel Manager startup config offline from a MAS spec or a groups file (the manager creates the groups itself when it starts); `mas-slim group-sync` brings an already running Channel Manager to the declared groups through the `slimctl channel-manager` subprocess, one command per change, and a rerun finishes a half-applied run. See `library-ioa/src/library_ioa/plugins/slim/slim.md`.
- Lifecycle hooks: a ctl-side plugin type `lifecycle_hook` called on `agent.opened`, `agent.closed`, `run.started` and `run.ended`, with a `Binding` per agent (MAS name, A2A and MCP urls, chain address, `did`, agent card), a `LifecycleHook` infra kind (`hooks`), `bind.hooks` in the Flavour, a timeout and an `on_error` policy per row, and a `check(run, params)` that `mas-ctl validate` and `run-mas` ask of every active hook. Wired into `serve`, `chat`, `tui` and `run-mas`; no row means no hook code is loaded. The `log` hook of `library-standard` writes one line per event. See `docs/references/lifecycle-hooks.md`. A hook is blocking or not (the plugin says, a row may override): a non-blocking one runs on its own worker, in order, and never stops a start. At exit, and on TERM or HUP, the hooks still open are closed and the queues drained (up to 30 s). A hook row may filter the events it fires for with `where`, on any attribute they carry (`agent_id`, `a2a_url`, `mcp_url`, `address`, `did`, `card.<path>`, `run.name`, `run.version`, `run.description`, `run.entry_agent`; globs, and between keys, or within a key). Every event and attribute is documented in `docs/references/lifecycle-hooks.md`. New events: `agent.failed` (the listener could not start or `serve` stopped with an error) and `run.failed` (the run did not succeed); a hook that fails on them never stops anything.
- Lifecycle hook `command` (`library-standard`): runs a command (`argv`, no shell, `{event}` `{agent_id}` `{address}` `{did}` `{a2a_url}` filled in) on exposure and run events, with an optional secret in the child's environment only. An agent is registered when it is exposed with one row that runs your own script.
- `run_skill_script` takes a `command` argument for one-off package commands (`uvx`, `npx`, `bunx`, `pipx run`, `deno run`, `go run`), run in the script sandbox (session state directory, skill folder in `MAS_SKILL_DIR`). Python skill scripts with PEP 723 inline metadata run through `uv run --script`, so they can install their own packages. See `library-skills/docs/user-guide.md`.
- Inbox: each agent owns its inbox (one host per agent and session, with its own queue, resend window, activation plugin and checkpointed state); a send puts the message in the recipient's own inbox instead of a host shared by the session, and the session drain waits on every agent's host.
- Inbox: a resent A2A message id runs one turn (the repeat gets the first result), tests per adapter for duplicate delivery, sender from the transport, and the SLIM frame id, and the docs say where each adapter takes the sender, that an id-less message is not deduplicated, and that a bridge loses the original sender, id and intent. See `docs/references/inbox.md`.
- An agent inbox: a call that used to fail with "a turn is in flight" waits in that agent's queue. Compile fills `spec.communication.receive_api` from the named plugin (`on-delegation` and `when_busy: queue` when the key is absent; `inbox`, `hybrid`, or `tool`). `send` reaches one peer through the host; a group post goes to each recipient's inbox; peers on one fabric share that host, keyed by the MAS agent id. `post` and `reply` are system tools for declared groups, offered only with `inbox`, `hybrid` or `tool`; with `tool`, the model also gets `read_inbox` and `peek_inbox`. A forged sender is ignored. SLIM carries `session`, `id`, `fields`; a SLIM channel message enters the members' inboxes; resent asynchronous messages are delivered once. A received message starts its turn from the inbox item: the sender, intent and message id reach the session ingress from the transport (not from the body), the HTTP A2A caller is the sender of its turn, a SLIM receiver rebuilds the peer label from the transport's sender, SLIM channel messages carry an intent and id, `align_send` keeps `message_id`, `metadata` and `session_hook`, a resent message id runs no second turn, `delegate_correlation_id` becomes the turn's upstream correlation, and the send tool no longer takes a model-chosen `context_id`. See `docs/references/inbox.md`.

- Plugin cards declare the state maps they publish and read (`maps: {publishes: [...], reads: [...]}` on a library row). Loading an agent and `mas-ctl validate` refuse a plugin that publishes a kernel map, a map with two publishers, and a read of a map no enabled plugin publishes; the error names the plugin to enable. The kernel gains two read-only maps, `usage` (per-agent LLM calls, tool calls and tokens, read back from `accounting`, which stays the only counter) and `roster` (agent id, role, model, filled when the session builds its agents). The `budget` plugin reads `usage`. See [State maps](docs/references/state-maps.md).
### Changed

- One compile path from a manifest to the spec a run holds. `mas-ctl compile`, `mas-ctl validate -o`, `run-mas`, `chat`, `tui`, `serve`, benchmark and controller runs merge overlays and overrides with `merge_agent_overlays`, `merge_mas_overlays` and `apply_overrides`, build each MAS agent with `compile_agent` (patches, next hops from the workflow, tool refs, defaults) and fill defaults with `fill_agent_defaults` against the resolved infra. `mas-ctl compile` resolves the infra a run would (workspace, user default, `--override .infra...`), so skills and tools folders, the local tool source and the default system plugins match a run, and an agent's folder (not the MAS's) is the base for its skills. The session no longer fills default system plugins itself, and the duplicate overlay, override and agent-patch code in the run path is removed. Overlays on a MAS compile now reach agents through the per-agent patches a run uses.
- A system plugin that nothing selects is no longer imported when an agent loads. The runtime imports a plugin
  only when `spec.system_plugins` names it and grants nothing implicitly. `mas-ctl compile` writes the defaults into
  `spec.system_plugins` (`mas.ctl.session.default_system_plugins`): `inbox` for a queueing receive API,
  `activate_skill` for listed skills, `run_skill_script` for a skill that ships scripts. A session runs the same
  function before it binds, so the compiled spec lists the plugins a run instantiates. The `default_enabled` row
  attribute, `SystemPluginBase.should_load` and `SessionContext.auto_inject_scripts` are removed.
- Which runs come next is a plugin: the new `run_selector` type (`select(pool, ctx)`, see `docs/manifests/run-selector.md`). `next_runs` strategies `remaining`, `successive_halving` and `score_driven` are builtin selectors in `library-lab` and a third-party library adds its own by name; the step takes `params` for the selector, and `keep_fraction` / `keep_n`, the strategy names `incomplete` and `score`, and `next_runs(...)` keep working. Unknown strategies fail with the list of registered selectors.
- `spec.communication.peers` entries take `delegate` (default `true`). `delegate: false` keeps a peer reachable (send, governance) but never a delegation target: no `delegate_to_<id>` tool, and a design pattern's next hop (`delegation_targets`) skips it; `reachable_peers` lists every declared peer. mas-ctl writes it for links a topology gives that `delegates_to` does not name; manifests that do not use `spec.topology` are unchanged. `workflow.nodes[].peers` is the MAS-level counterpart.
- Test support moved out of the runtime and library packages into one development distribution, `mas-lab-testkit` (`testkit/`, namespace `mas.testkit`): `contracts` (identity, layer and agent_comm checks), `mocks` (`MockScripted`, `MockSignedBadge`, `MockPresentationExchange`, `MockChannel`, `MockLower`, `MockLink`), `ctl` helpers and the `hostenv` pytest plugin, which pytest now loads by entry point (drop `pytest_plugins = ["mas.runtime.hostenv_pytest"]` and `-p mas.runtime.hostenv_pytest`). The `signed_badge` identity scheme is registered by the testkit's own library, so the tutorial that names it needs the testkit installed. The old modules (`mas.library.standard.testing`, `mas.ctl.testing`, `mas.runtime.hostenv_pytest`) are gone.
- The `none` scheme, the scripted mock and the signed-badge and presentation-exchange mocks refuse `describe`, `revoke` and `handshake` for an identity they do not hold (`no_credential`) instead of answering for the one they do.

- The deterministic design patterns `deterministic_voting`, `deterministic_staged_debate`, `deterministic_supervised` and `deterministic_verifier` ship in `library-standard`, next to `deterministic_parallel`, not in `library-lab`: a manifest or a debate outside the lab no longer needs the lab library. Their ids and URNs are unchanged. The Python modules moved from `mas.library.lab.plugins.design_patterns` to `mas.library.standard.plugins.design_patterns`; code that imported them by module path must change the import.
- `deterministic_staged_debate` follows Du et al. 2023 (`gsm/gen_gsm.py`): later rounds get the other agents' full previous replies in anonymous fences, simultaneously; majority vote after the last round (ties: first seen). `params.answer`, if set, extracts only for the vote. The prompts are params (`first_prompt`, `debate_prompt`, `peer_block`, `peer_join`, `no_peers`, `answer_format`), so other debates, such as the agent-scaling Decentralized preset, are a parameter set (see `docs/manifests/agent.md#deterministic-patterns`). How many agents take part is `spec.communication.peers`.

- Skill scripts (`run_skill_script`) run with their working directory in a per-session state directory, `<skills_state_dir>/<session id>/`, not the skill's own folder. The new `skills_state_dir` field on a `protocol: local` tool server sets the root; unset, it is a `skill-state` folder inside the run's folder (a lab or benchmark run), with no infra file needed, and the XDG state root's `mas/skill-state` when there is no run. Each script gets `MAS_SKILL_STATE_DIR` (its session directory) and `MAS_SKILL_DIR` (the skill folder). A script that read a file relative to the working directory must use its own `__file__` or `MAS_SKILL_DIR` instead (v0.2.0 ran scripts in the skill folder). `activate_skill` ends the skill content with `Your agent id: <id>`, so an agent can name itself to a script that asks for it (the Concord skills take `--me`).

- A run's fixtures start together and stop together, not one after the other. A fixture starts after the earlier fixtures its command or `env` names (`${fixture.<name>.url}`, `${fixture.<name>.port}`) and in the same wave as the ones that name nothing in common; the run waits for the slowest start and the slowest stop, not for the sum. The health probe polls every 10 ms (it was 50 ms) and a stop checks for the process group's end every 5 ms (it was 20 ms). A lab whose runs each start four fixtures spends about half as long starting them.
- A Control or Flavour `agents:` selector may be `{not: <selector>}`: every agent the inner selector does not match (`{not: $entry}`, `{not: leaves}`). It replaces the retired `$not-entry`. Inside `not`: `$entry` (with no entry it matches nobody, like `$entry`) or group ids; any other name is an error, not "everyone".
- `$delegates` and `$not-entry` are removed from Control, Flavour and Overlay selectors, from `--control REF@SELECTOR` and from the overlay `patch.agents` keys. They matched nobody on a mesh or a ring, and a governance Control that matches nobody fails open without a message. Using one is now an error that says what to write instead: a group id (`spec.agency.groups`, a `count` group, or a group a topology publishes, such as `leaves`) or the agent ids; in an overlay, the agent ids. `$all` and `$entry` stay. `delegate_ids` is gone from the selector functions in `mas-ctl`.
- `deterministic_supervised` takes `params.supervisor` and `deterministic_verifier` takes `params.verifier` and `proposer` (agents, by name); without them the roles are the ones the peer order gave (the last peer supervises; the first proposes and the second verifies). Their prompts are params (`review_prompt`, `verify_prompt`, `result`), and the verifier returns the proposal with the verdict. `deterministic_staged_debate` takes `{own}` (the agent's own previous full reply) and `answer` (a regular expression: the text it matches is voted on after the last round; debate prompts still carry the whole replies). An unknown param of a deterministic pattern ends the turn with `PLUGIN_ERROR`. See `docs/manifests/agent.md#deterministic-patterns`.
- For pattern authors: `dispatch_parallel` takes a mapping of agent to task; `majority_vote` returns `None` when there is no answer; a `_DeterministicBase` subclass implements `_advance(st, q, run, config)` on its turn state and reads replies with `_replies(run, since)`.
- The live-LLM slot scheduler (`llm_scheduler` infra middleware) now lives entirely in `library-standard`: its store and policy moved from `mas.runtime.engine.llm_scheduler` to `mas.library.standard.lib.llm_scheduler`, next to the plugin. The runtime holds no pacing code and no pacing names: the `MAS_LLM_RPM` family of variables is declared by the scheduler's library through `mas.runtime.envkeys.declare_lab_keys`, which `mas-ctl` and `mas-lab` call at start, and a stack without the middleware paces nothing. `mas.runtime.envkeys.LLM_SCHEDULER_KEYS` is now `LLM_KEYS` (model, cache and HTTP retry variables only). Update any import of the old module.

### Fixed
- Removed: the legacy `experiment` pipeline step of library-lab and the `git_worktree` related-state and sandbox plugins; a manifest that names one now fails to resolve. Use `copy_dir` instead of `git_worktree`.
- Fix: the confined sandbox no longer unpickles what the confined body returns; results come back as JSON and exceptions are rebuilt only from builtin types; a timeout kills the whole process group and a cancelled call kills the child.
- Fix: Neo4j labels and relationship types are validated, property keys are quoted; non-scalar properties (tuple, set, date, Decimal, bytes, Path) are stored as JSON or text on nodes and edges alike, and a stored text that only looks like a JSON value is returned as text.
- Fix: `copy_dir` restore raises for a ref it did not make or a missing saved copy; capture is atomic and counts empty directories; the fingerprint no longer collides.
- Fix: a tool's own `TimeoutError` was reported as the engine timeout; an abandoned turn and an abort now answer the calls queued behind a held call; the same engine usage is no longer counted twice; a zstd trace cut by `traces.max_bytes` keeps the records that fit; the sandbox root no longer depends on the current directory.
- Change: a project is the nearest directory that holds `config.yaml`; the walk stops there and never reaches the filesystem root, and `$HOME` counts when it holds one.
- Change: an unknown design-pattern param logs a warning once for `react` and `single_pass`; `params.strict_params: true` refuses it. `StackConversation` `max_messages` keeps whole user turns and always the newest turn.
- Add: `gov_skill_allowed_tools` `restrict_scripts` (default false) makes `run_skill_script` obey the lists; spec entries such as `Bash(git:*)` match the tool `Bash`; a skill that restricts cannot be unloaded while enforced; a widening activation logs a warning.
- Change: `observability.native.max_bytes` must be an integer >= 1 (0 is refused, not read as no cap); a `FanOutEmitter` whose emitters all fail raises; `run.json` records `source_hash` (`mas_lab_commit` is the same value under its old name).

- An experiment `dataset.filter` value can be a list: `filter: {id: [a, b]}` keeps the items whose id is any of them (it matched one value only).
- Two agents that call each other at the same time no longer wait on each other for ever, and agents run several contexts at once. A context id is the activation token of a turn: an agent runs one turn at a time in each context id and turns in different contexts run side by side, each on its own instance of the agent (built by the instance's `conversation_factory` and wired like the first). A delegation (intent `task`, what `delegate_to_<id>` sends) opens a context of its own at the peer, derived from the sender's context, the sender and the recipient, so a moderator can delegate to five agents at once and a delegation that comes back to its starter lands in a new context and runs; `ask`, `inform` and `publish` keep the sender's context, and no context id means the agent's default one. A second message for a context that is busy waits in the inbox (`when_busy: queue`, the default). The one case that can never be answered, a call into a context whose own turn waits for a call it sent, is declined at once with `busy waiting` (receive API option `when_waiting: decline`, the default; `queue` lets it wait). Each host marks only its own agent's wait, so nothing reads another host and it holds across processes. This replaces the `wait_path` field (removed from the envelope, the inbound send record and the SLIM frame) and the receive API option `max_chain` (32): an echo that nothing waits on is bounded by the `turn_end` plugin (`max_turns`, `max_s`). An agent that cannot be rebuilt keeps one instance and its turns queue.
- A MAS overlay can patch an agent's `turn_end` (`patch.agents.<id>.turn_end`); the per-agent patch schema of a MAS overlay did not list it, so `mas-ctl validate` refused the overlay.
- A run waits for the inboxes to empty after the entry agent answered with no time limit (was 30 seconds, which cut a ring of model calls off with `inbox did not drain`); the run's own timeout and `turn_end` bounds keep it finite.
- `mas-ctl run-mas --seed N` and a lab `seed:` no longer send a seed to a model the catalog says takes none: Claude models are marked `seed: {supported: false}` (a proxy in front of them answered 403), and a versioned Bedrock id such as `global.anthropic.claude-haiku-4-5-20251001-v1:0` now resolves to its catalog entry.
- `opentelemetry-sdk` is held below 1.46 in the telemetry extras: 1.46 removed `LogExporter`, which `ioa-observe-sdk` (up to 1.1.3) still imports, so the telemetry tests failed on a fresh install.
- `mas-lab serve` mounts the demo UI stream again (the gallery at `/`, the `/ws` socket, `/api/commands`), as `docs/ui/live.md` and `task demo-ui` say. It was dropped when the controller API took over the routes. Every controller route wins over the UI's catch-all. The controller bearer token (or the `ui-ingest` secret) now guards `/ws` too, and a socket opened by a page from another site is refused.
- An agent id with an underscore (for example `risk_assessment`) now joins a SLIM node. The bindings accept only letters, digits and `-` in a connection label and panicked on anything else, which surfaced as `slim binding error (InternalError)` after the first agents had already connected; the label now maps every other character to `-`. The agent's own name on the node is unchanged.
- A session an identity hook refuses no longer leaves requests on the wire that depend on timing, and a session a hook closes is no longer cut off while it ends. The MCP client now holds the SDK's `initialized` notification (and so the event stream the SDK opens after it) until the session hooks have accepted the session: before, they were sent while a handshake was still running, so a refused handshake left a `POST` and a `GET` that were sometimes on the wire and sometimes refused locally, from run to run. And `disconnect` now waits for the sessions a hook told to close, so their closing `DELETE` is not cancelled by the loop stopping under it.
- A scenario's `infra_refs` are part of its trace-cache key. Before, the key used the run-wide infra for every scenario, so two scenarios that differed only by `infra_refs` (for example one with an identity row and one without, or two limits) shared one `.run_ref` and trace folder, and a cached run of one could be replayed for the other. The key also carries a digest of each infra file, so editing a file behind the same path runs again. A portable cache still ignores the infra.
- Observability plugins take records that are not kernel transitions: `ObservabilityPlugin.on_record(record)` next to `on_transition`, fed by `publish_record(record)` (`mas.runtime.boundary.obs.records`), which also puts the record on the live stream. Every plugin bound for the run gets every record and needs no knowledge of the library that published it: the base class dumps it through `write_record` (default one JSON line on a logger); the native plugin writes it to `events.jsonl` (`category` from the record's `source`), the OTel plugin as a `Record` point span. Identity events (`identity.present`, `handshake`, `verify`, `challenge`, `revoke`, `gate`, `startup`, value-free) now go this way, so replay, the demo UI and `mas-lab telemetry` see them and `mas-ctl run-mas` records them, and a lab delivers each to its pipeline channel once, not twice. The vocabulary is in `docs/references/identity.md`.
- `mas-lab telemetry convert` shows a tool call that governance refused: a `ToolCall` span with ERROR status and `mas.governance.decision_type`, `reason`, `policy_name` and `hook`, even with the governance layer off (the layer still adds the decision points). Before, the call ended without starting and no span existed. Any span that ends with a failed status now also carries OTel status ERROR; before no span ever did.
- An app with no Identity row loads no identity code: the `identity` system plugin imports the identity library when it binds, not when the registry lists it.
- The controller socket no longer needs `MAS_CONTROLLER_SOCKET` under a long home directory: when `<mas dir>/controller.sock` exceeds 100 bytes the default is a short hashed name under the temporary directory (client and daemon agree), and an explicit path that is too long is refused with the way out instead of `AF_UNIX path too long`.
- Tutorial 16 (identity) runs as documented. The desk's tool file now sits in the agent's folder (`agents/desk/tools/`, ref `./tools/get_fares.tool.yaml`): the old `../../tools/...` ref left the agent's allowed roots, so `mas-ctl chat` and `mas-lab benchmark run` stopped with `path escapes allowed roots`. The README keeps its arguments in an array (`ARGS=(...)`, `"${ARGS[@]}"`), which splits in zsh and bash; the unquoted string did not split in zsh.
- A plugin tool reads the run's dataset fixtures and overlay params again. Since tools got a frozen context (v0.2 work on async tools), `tool_fixture(ctx, name)` returned `None` and `ctx.runtime_params` was empty inside every plugin tool, so a mock tool driven by `inputs.tool_fixtures` or `spec.params` failed with its own "no fixture" error. The frozen `ToolCallContext` now carries read-only copies of both.
- The A2A request handler still checks required extensions when a2a-sdk 1.4.0 stores that setting as a boolean on the handler (it used to call that boolean and answer INTERNAL_ERROR).
- `mas-lab benchmark run --scenario-id`, `--single-run` and `--limit-scenarios` (and the dry run with them) no longer stop with `design references unknown scenario` on an experiment with a `factorial` design: the count of items skipped by scenario now sees every declared scenario, as the plan does.
- The note "Unable to resolve context window for model ...; using fallback 128000" is logged at info level (`-v`), not as a warning on every run with a model that has no declared context window.

- `--override '.mas.spec.agency.agents[id=<id>].count=N'` sets the number of agents of an agency entry. It was accepted and ignored: the overlay merge handed `count` to the agent instead of the entry. A count outside 1 to 256, or not an integer, is an error.

- A session loaded from a checkpoint no longer gets its call ceilings back in full (`spec.budget`, `budget@v1`): admitted LLM and tool calls are counted on the session `accounting` map, kept in checkpoints, and not given back by `/backtrack`. Refused calls answer the client with the same texts as before; the history summarizer and the truncation retries count on the same ceiling; the ceiling holds with governance off and the default governance policy keeps applying.
- A governance TERMINATE carries the plugin's reason in its boundary error, so the client reads it (it was empty).
- Loading a checkpoint checks every map against its declared types before it applies any, with one error naming the map and the field; a map or field the checkpoint does not name stays as the session has it, so a checkpoint without `maps` loads and the system prompt is re-derived from the (possibly edited) manifest. A skill kept with `/skill` and `/steer` text are saved; neither doubles after a backtrack.
- The checkpoint schema allows `system_plugins`. A system plugin that held state wrote a checkpoint the validator refused.
- A run-wide `.infra` model-mapping override now reaches the LLM the agents use, and any run-wide `.infra` override is part of the trace-cache key. Before, `--override '.infra.spec.models.mappings.m=azure/gpt-4o'` changed the merged view only, so the model name went out as written (an HTTP 403 from a gateway), and changing the override skipped every run as cached and reported the old results. A portable cache (`trace_cache_portable`) still ignores the infra, and overrides under `.mas` or `.agent` are unchanged.
- A failed model call over HTTP names the model and host it was sent to (`LLM request failed: HTTP 403 (model 'x' at host)`), read from the request, so a model name the endpoint does not serve is visible. The 401 and 403 hint now also says to map the model name under `models.mappings`. The response body is still never copied.
- The Rolling Packages workflow and the release tag step name packages the way `scripts/version_manager.py` keys them (`mas-lab-component-bench`, not `bench`; `mas-lab`, not `lab`), so the rolling build stops failing with `KeyError: 'lab'`. An unknown package name is an error instead of a silent fallback; a test keeps the workflows and the script in step.
- `executor.timeout` (and the old `schedule.timeout` it still loads) bounds each in-process lab attempt, not only the worker pool. A timed-out attempt is an error (`run timed out after Ns`) and is retried like other transient failures.
- Taskfile `version`, `release-tag` and `release-minor` call `version_manager.py get mas-lab`, not `lab`.
- A benchmark run ends its session: the tool connections its agents opened (an MCP session, a server process) are closed when the run's last turn is done, not when the process exits. Before, every run left its MCP clients open for the life of the lab process; a client of a fixture that had stopped went on retrying its event stream against a closed port. `ManifestToolProvider.close()` closes the providers it holds.
- A human hold answered with skip on the last call of a batch no longer asks the entry agent's model: with nothing left to run, the design pattern decides what follows, as after a denied call. A deterministic pattern used to get a model call it has no use for, and the turn never ended.
- Deterministic design patterns keep their turn state in the kernel's state (`q.dp_data`), not on the plugin: a checkpoint restored mid-turn into a new kernel finishes the turn (it used to end with "no participants"), and the kernel's rollback of a failed step also undoes the pattern's progress. This holds for `state_machine` too (variables, child pattern, regions); its `elapsed` now reads the wall clock.
- A delegate's reply is read by agent, with the outcome the kernel recorded: the ledger row keeps the engine's `failure_class`, and `RunEvent.outcome` says `answer`, `failure` or `refusal`. A blocked call's denial text no longer counts as an answer or a vote, an `ERROR` row no longer shifts the other replies, and outputs are labelled by agent name (`=== billing ===`, `=== billing (failure) ===`), not by position.
- A parallel batch with every call denied goes back to the design pattern instead of the kernel calling the model: a deterministic pattern answers from the denials with no model call; a ReAct loop still asks its model once.
- A batch a design pattern sends itself gets no declared call ids (it used to reuse `call_0_<i>`, or the ids of an earlier model reply, for every batch of the turn).
- Deterministic patterns skip peers the spec or the running spec marks `enabled: false`.
- A tool result that ingress governance skips is recorded as a refusal (`RunEvent.outcome`), not as an empty answer, so a deterministic pattern no longer counts it as a reply.
- `plan_execute` and `tree_of_thoughts` restart from their first phase each time a state machine starts them as a child, and reset only their own keys, so a second such child no longer begins stale.
- `deterministic_linear` gives each peer after the first the user's task with the previous answer (param `handoff`); a failed or refused peer ends the chain.
- `deterministic_voting` and `deterministic_staged_debate` vote on answers case-folded with whitespace collapsed (ties go to the first seen); the debate takes `rounds` (default 2) and, on later rounds, shows each agent the other agents' full previous replies.
- A failed model call (`LLM request failed:`) or a failed send to a peer (`[send] agent … failed` / `not available on bus`) anywhere in a run's output fails the run, not only when that text is the whole output. A 401 or 403 stays non-retryable. A send that failed on an `llm_cache miss` does not.

### Added

- `spec.topology`: a MAS names a shape (`full_mesh`, `star`, `ring`, `pipeline`, `custom`) instead of listing links: `topology: ring`, or `{kind: star, params: {hub: boss}}`. A `topology` plugin in `library-standard` expands it over `spec.agency.agents` and returns each agent's reachable peers, the groups it publishes (`hub`, `leaves`, `first`, `last`: names for selecting agents, not shared channels) and a default entry agent; `mas-ctl` only loads the plugin and writes them to `workflow.nodes[].peers`, `spec.agency.groups` and `workflow.entry` (when none is named). An unknown parameter, a `directed` that is not a boolean, an empty roster, and a group that shares an id with an agent are errors that `mas-ctl validate` reports. An overlay that sets `topology` replaces it. `params.members`, `hub`, `order` and the ends of `links` name agents or groups, which mas-ctl resolves to agent ids, so the same topology fits any `count`; the topology never creates or renames agents. A `count` entry takes `member_name` (`"leaf-{id}"`, `{id}` from 1, `{group}`) to name its agents. Write another shape by subclassing `mas.library.standard.lib.topology.Topology`. See `docs/manifests/mas.md#topology`.
- Group sends: a `send` to a group name goes to the members the sender's `communication.address` picks, resolved when the send happens (a member that is not a declared peer, or that was taken away, is skipped). A `comm_pattern` plugin type with two built-ins: `all` (default, every member) and `round_robin` (one member per send, in turn; the count is kept in the checkpoint). The reply is one `[member] reply` line per member, a failed member is tagged `[send] failed`, and a cancelled send stops waiting for the other members (a message the inbox admitted keeps its turn to the end). `mas-ctl` writes each agent's addressable groups (those it reaches whole and those it belongs to), refuses a group named like an agent or one of its peers, and checks `communication.address`. `deterministic_parallel` takes `params.group`; `labs/agent-count.lab` has a second, balanced arm (`b2` to `b16`) that sends each question to one worker through `round_robin`. `post` uses the same groups: it publishes to a group of the agent's `communication.groups` that it belongs to, into each other member's inbox (before, it refused every group on the default link). See `docs/manifests/agent.md#sending-to-a-group`.
- The identity conformance kit holds a scheme to invariants, not only examples: no randomness outside `verify`, fail closed on hostile requests and inbounds (fuzzed), no stale evidence after `valid_until`, reusable evidence that depends only on the host's cache key, concurrent presentations and racing challenge answers, tampered credentials refused (strings nested in `meta` included; forged inbounds randomize `meta` as they do headers), `verify` does not mutate its input, bounded memory for challenges and caches, revocation final and idempotent, `describe`, `revoke` and `handshake` bound to the identity they name, delegation that never widens for any requested grant and stops at the depth cap, and an opt-in expiry probe for verifiers. The checks come with `SchemeConformance`; each is proved by a broken double. See [Identity](docs/references/identity.md#invariants).
- `deterministic_adversarial_debate`: Liang et al. 2023 (arXiv:2305.19118). Two or more debaters, `params.debaters` (the first is the affirmative side) and `params.judge` (default: the last peer is the judge and the others debate). The affirmative gives the base answer, then each round the debaters speak in turn and the moderator answers a JSON verdict; a non-empty `answer` ends the debate; after `rounds` (default 3, at most 10) without one, the judge is asked for the candidates and then for the final answer. All prompts are params.
- `deterministic_orchestrated_rounds`: the Centralized architecture of agent-scaling (Kim et al. 2025, arXiv:2512.08296). A lead peer (`params.lead`, default the first peer) plans JSON subtasks, writes guidance per worker each round, the workers run as one parallel batch, and the lead synthesises; rounds stop on the paper's rules or after `max_rounds` (default 5). Hybrid is this pattern plus worker-to-worker `spec.communication.peers`, not a flag. Independent is `deterministic_parallel`; Decentralized is `deterministic_staged_debate` with a preset.

- `mas-lab dataset list DATASET` and `mas-lab dataset show DATASET ITEM_ID [--json]` read the items of a dataset manifest from the command line, with its mapping applied. `show` prints the prompt only, so `-q "$(mas-lab dataset show DATASET ITEM_ID)"` runs an agent on one item. The `dataset extract` and `dataset eval` commands that were never registered are now part of the same group.

- An LLMProxy leaf with `models.allowed: "*"` (or `["*"]`) discovers the models its endpoint serves once per process, asking it the way its `protocol` does (OpenAI-compatible kinds including `openresponses`, `anthropic`, `gemini` and `azure` on a `/openai/v1` endpoint; `vertex` and `bedrock` cannot list and say so), and a short model name no mapping covers resolves to the discovered id (exact id, then whole path segment or a dated/versioned stem; several matches are an error). A failed discovery logs a warning and keeps the explicit mappings. See `docs/manifests/infra.md`.
- `state_machine`: the `matches` operator on a transition (a regular expression found anywhere in the text) and `fail: true` on an `end` state, which ends the run as failed (as a child or a region its outcome has `ok: false`).
- Named state maps in checkpoints. A plugin that extends `Stateful` keeps its `state_field` fields across a load (`--load-checkpoint`, fork, resume) and `/backtrack`; a `cumulative` field is kept by a backtrack. Kept this way: call counts, identity revocations (the layers of a run declare their wallets into the session), activated skills, tool state, `local-group` link inboxes (kept on a backtrack, taken from the checkpoint on a load), `:memory:` semantic memory rows of a host that embeds the plugin, governance and HITL operator state. A map name is unique in an agent (a second instance of a Stateful governance plugin is named `<agent>/<plugin>/<n>`); a time is a `time.time()` value. Restore is all or nothing: every map is checked first, applied together, and put back if anything fails; a checkpoint the writer produced always loads. Identity permits are process-local and never in a checkpoint; the identity guard keeps no state and allows a held call only after a human approval. Accounting counts a batch of any size once and stays aligned when the call ids are rewound, `/reset` included. With `spec.budget`, an agent-loop task counts as one tool call and is refused over `max_tool_calls` (v0.2.0 did not count loop calls in the engine tracker); a TERMINATE tells the client only a budget ceiling's refusal; `RuntimeInstance.from_parts` raises `ValueError` when `spec.budget` is set and the engine is not a live LLM engine. See [snapshots.md](docs/references/snapshots.md#state-maps).
- `budget` takes `on_exceeded: terminate | respond`, and a governance plugin may implement `admission_refusal` for the engine's own LLM calls. `spec.budget` is a `respond` ceiling.
- A scenario's infra files can name the run's own fixtures and the run variables (`${fixture.<name>.url}`, `${run.key}`), filled in per run after its fixtures are up, so a tool server or an identity row reaches the instance of its own run. See `docs/manifests/environment.md`.
- Scenarios can declare `infra_refs`: the infra files their runs load instead of the workspace ones, so scenarios that differ in tool-server or identity rows run in one experiment. See `docs/manifests/experiment.md`.
- World events: a trigger's action can use `${experiment.id}`, `${scenario.id}`, `${item.id}`, `${run.id}`, `${run.attempt}` and `${run.key}`, so one action can name the run it fires for when runs share a service. See `docs/manifests/environment.md`.
- A run is complete only when the executor says so. An error, a timeout, a lost worker, or a hidden-in-output failure is incomplete, marked `error`, and scheduled again (auth, TLS, and a malformed spec are not). `Retry-After` lengthens the wait. A batch pipeline stage does not start on an incomplete run; a resumed batch re-runs the ones left in error. Live stages still receive whatever arrives. See `docs/manifests/completeness.md`.
- Pipeline stages declare `mode: batch`, `live`, or `mixed`. A live stage feeds a batch stage only through a completeness gate. See `docs/manifests/completeness.md`.
- The pipeline is a block next to generator, scheduler, executor, retrier and analyzer. A step may call `schedule_batch`, `batch_status`, `stop_batch`, and `next_runs`, bounded by `max_scheduled_batches` (one budget per pipeline run). A batch runs in the controller when one is up, otherwise as a child `mas-lab benchmark run`. Shipped steps: `schedule_experiment`, `await_batch`, `next_runs`, `propose_prompts`, and `inject_experiment` (model-chosen item ids are made safe and unique; the design stays whole and a run-plan file narrows the next batch). `catalog()` is the typed data a UI needs; there is no UI code in this tree. See `docs/manifests/pipeline-assembly.md`.
- `retries: 0` on the retry layer is one attempt. A refused call is a classified failure. `llm_call_end` records `retry_count` and `error_class`. The `llm_scheduler` layer lowers in-flight on a refusal and raises it while calls stay clean.
- Experiment `design.plugin` names a `scenario_generator` (builtins `cartesian`, `coupled`, `one_factor`, `factorial` in `library-lab`). A lab-local library can add another. `design.mode` and the old top-level generator keys still load and are rewritten to `plugin` + `params`. See `docs/manifests/experiment.md` and `docs/manifests/scenario-generator.md`.
- Experiment `schedule.plugin` names a `scheduler` (builtins `coverage`, `depth`, `as_generated`). Omit it and the generator's default is used. `schedule.ordering` and `schedule.strategy` still load and are rewritten to `plugin`. See `docs/manifests/experiment.md` and `docs/manifests/scheduler.md`.
- Experiment `executor.plugin` names an `executor` (builtin `native`): it runs a run once. Timeout, workers, and the application runner live there. The batch host still owns cache, resume, and `result.json`. Keys still on `schedule` load and are rewritten. See `docs/manifests/experiment.md` and `docs/manifests/executor.md`.
- Experiment `retry.plugin` names a `retrier` (builtin `native`): a pure `decide(history)` that says whether a run runs again and after how long, used between attempts in one process and between CI rounds. `max_attempts` and `retry_backoff_s` moved from `executor` / `schedule` / `execution` to `retry.params` (old places load with a deprecation warning). See `docs/manifests/retrier.md`.
- Experiment `analyzer.plugin` names an `analyzer` (builtin `native`, a completeness summary) that reads a results tree and never runs a run. See `docs/manifests/analyzer.md`.
- Generation, scheduling, execution, retry and analysis exchange two files: a run plan and a results tree (each run folder carries its own `result.json` with `attempts`). `mas-lab benchmark runs plan | retry | merge | summary` and `benchmark run --run-plan` run each step on its own, and `.github/workflows/lab-experiment.yml` runs the shards as a matrix on separate runners with automatic retry rounds. See `docs/manifests/ci-sharding.md`.
- `--strategy` on `benchmark run` is removed; use `--scheduler`.
- Identity contract (`identity-contract/0`, provisional) in `library-standard` (`lib/identity`): a record builds a wallet, a holder of identities, that lists them (`identities`), selects one for an audience and task (`select`) and shows it (`present`, phases `initiate`, `challenge` and `sign`). Optional `Verifier`, `Describer`, `Revoker`, `Handshaker` and `Delegator` (derive a narrower identity into the wallet; a `Grant` only narrows). A secret param is a `SecretRef` revealed only inside the call that uses it. The contract is types and Protocols only; `rules` checks what a scheme returns, the plugin type `identity_scheme` has the explicit `none` scheme, and `testing.identity_conformance.SchemeConformance` is the conformance kit with fakes and a scripted double. A harness is bound to it in a later change; absent, nothing changes. See `docs/references/identity.md`.
- The identity layer and its caller put the contract on the protocol edge. A `Caller` is the one door to a wallet: a scheme that fails is `unavailable` with no text, every scheme call is bounded (`unavailable:timeout`), output is checked, evidence past its end is `expired`, and a `revoked` from any wallet operation revokes the identity, drops its cache and closes the sessions opened with it. The `identity` layer (a `layer` plugin) presents on MCP, LLM and A2A calls, answers one 401 or A2A challenge, signs on `phase="sign"`, runs the session handshake, and verifies inbound callers before a handler runs; `scope: process` shares one wallet across layers. Events are a small closed set (`identity.present`, `.handshake`, `.verify`, `.challenge`, `.revoke`) with no value in them. Stack hooks: `SessionHook`, `AuthorizableTransport`, `PeerChallenge`, `Unauthenticated`, and `SendContext.metadata`, `session_hook` and `message_id`. See `docs/references/identity.md`.
- Identity is infra, bound by `mas-ctl`. An `Identity` infra document holds records (a scheme and its params; a secret param is a `{secret: NAME}` reference, never a value), and an `identity` layer on a tool-server stack, an LLM stack or an agent chain names one: the Flavour that binds the stack gives the layer the record's scheme and params and the agent's id. Agent, MAS and Overlay manifests never name an identity (`mas-ctl validate` refuses `identity`, `identities`, `credential`, `credentials` under `spec`). A record whose secret is not set stops the start with one `identity.startup` event (`refused:missing_secret`, no value). `mas-ctl identity list | check | describe` read the records as a session would (`check --require-gate` makes an agent that holds a record without an `identity-gate` an error). `identity-gate` is a governance plugin that refuses a tool call before it starts from the public view of the wallet the agent holds (`no_identity`, `credential_revoked`, `scope_uncovered:<name>`, `gate_stale`, `gate_error`; `interaction_required` holds), in a small requirement grammar (`parse_requirements`, `GateConfigError`), with `identity.gate` events and no fact in them. `signed_badge` is registered as a reference double for tests and tutorials. See `docs/references/identity.md`, `docs/manifests/infra.md` and Tutorial 16.
- The agent can manage its own identities. `Surface` (`lib/identity/surface.py`) is a plain facade over the wallets the identity layer registered for it: list, describe, delegate a narrower identity (the caller checks that it narrows) and revoke, all value-free. The `identity` system plugin, declared only, gives the model four tools over it (`identity_list`, `identity_describe`, `identity_delegate`, `identity_revoke`) that work on ids and never return a credential; an argument the schema does not name is refused. `identity-guard`, a governance plugin, blocks `identity_delegate` and `identity_revoke` unless its `allow` policy opens them (`true`, or `hold` for a human), and publishes an `identity.gate` event for each decision. Tutorial 16 step 5. See `docs/references/identity.md`.
- `mas-ctl secrets migrate [--write] FILE...` rewrites the removed `*_env` keys and `env:` strings of YAML files into SecretRefs and plain values, keeping a `.bak` copy and printing the `secrets set` command for each secret. `mas-lab init` finds files with those forms in its config and offers the rewrite, and the load error names the command.
- Messages may be a string or a list of text and media parts (image and PDF file, keyed by sha256). Bytes live in a host media store. Media is accepted on user turns only. Audio, video and non-PDF files are refused before a provider is called. One shared helper maps them on every protocol layer: chat-completions `image_url` / `file`, Open Responses `input_image` / `input_file`, Anthropic `image` / `document`, Gemini and Vertex `inline_data`, Bedrock Converse `image` / `document`. Dataset items accept `{parts:}` with `{text}`, `{image:{ref}}` and `{file:{ref}}` (pdf); a turn with only text loads as a string. The live engine and the HTTP protocol layer gate media against the catalog before a provider is called. A missing digest is `MediaMissing`. The directory store reads only a 64-character hex digest under its root. Text-only cache keys, run hashes and previews stay the same. See `docs/references/multimodal.md`.
- LLM model catalog entries may list `modalities.input` / `modalities.output` (`text`, `image`, `audio`, `video`, `pdf`). `ModelCatalog.accepts_modality` is true for an unknown model and for a known model that omits the field; otherwise it is membership in that list. Audio, video and non-PDF files are still refused. `scripts/sync_model_catalog.py` refreshes context, output, modalities and pricing from models.dev without rewriting hand-written settings; it unions modalities with the catalog list and does not write an empty list over a missing field. models.dev is listed as a third-party reference (not a protocol) on the Open standards page; `NOTICE` keeps the MIT notice. See `docs/manifests/llm-model-catalog.md`.
- `experiment.overrides` lists `PATH=VALUE` assignments (`.mas`, `.agent`, `.infra`, the `mas-ctl run-mas --override` grammar) that every run of every scenario applies; `mas-lab benchmark run --override` with such a path adds to it, where it used to fail on the root. A lab can now carry an endpoint setting, a model or a request field for all its runs.
- An agency entry in a MAS can set `count: n` (1 or more). The entry implicitly creates a group named after its id, and mas-ctl expands it into the agents `<id>-1` to `<id>-n`, each from the same `ref` or inline definition, and rewrites `delegates_to` and group workflow nodes to the copies. `workflow.entry`, `spec.entry_agent`, and `node.agent` accept a group only when there is one copy. Overlay patches name the authored group id. Control `agents:` and Flavour `bind.agents` that name the group apply to every copy, and a copy-specific key wins. A MAS overlay can also set counts with `$op.count: {id: n}`, which leaves the other entries alone. `spec.agency.groups` names explicit groups of agents (agents or count groups, no nesting) with the same behaviour; an overlay `$op.remove` of a group id removes its members, and of a member leaves its groups. See `docs/manifests/mas.md` and `docs/manifests/overlay.md`.
- `labs/agent-count.lab` is a sample lab: a moderator sends one question to 1, 2, 4, 8 and 16 identical workers (`count` set by overlay), ten runs per cell. `eval_metric` plugins score agreement, accuracy, majority correctness and token cost per run, and the standard `collect_metrics`, `compute_ci` and `plotnine` steps give confidence intervals and figures. See `labs/agent-count.lab/README.md`.
- A dataset item can list the `scenarios` it applies to (one id or a non-empty list; an undeclared id is an error); the planner skips it in the other scenarios (no run and no run folder), including a coupling that names the item in a scenario it does not list, and reports `n items skipped by scenario` in the dry run and at the start of a run. Omitted means every scenario. See `docs/manifests/dataset.md`.
- Native `transport.*` events for protocol-boundary telemetry (A2A, MCP, SLIM): typed hooks, optional SDK-span intake with per-protocol classifiers, native KG handlers for the facts SCOPE's norm already maps (`message.*`, agent card, tools discovered), and observe-sdk aliases on the otel sink so SCOPE sees the same A2A/MCP/SLIM records as other apps. Capture is `native.transport`; projection (`none`/`contract`) and aliases are `otel.transport`. Listing native turns capture on (hooks on, internals off); listing otel turns aliases on. `--transport-observability` flips a protocol. `propagate_metadata` (session id and sender name in A2A message metadata) is off unless turned on. See `docs/references/transport-observability.md`.
- A governance plugin can check a HITL answer before an ALLOW takes effect: the optional `evaluate_hitl_resolve(request, resolve)` may return `BLOCK` (an exception also blocks; first deny in the chain wins), so an approval that did not verify never starts the call; an approval covers only its own call unless `hitl_once_per_turn` is set. `spec.governance.hitl_responder` hands a mapping (SecretRef objects for secrets) to the HITL responder `hitl_mode` names. A new user input clears every turn-scoped field of the kernel state (HITL block, skip and turn-wide approval, governance retry count, CoT pass) for every design pattern; only some patterns did, and the retry count was never cleared. Each field of `QProduct` now declares its scope. A run with no operator now refuses a hold unless the spec sets `hitl_mode: auto-approve` (it used to approve). See `docs/manifests/governance.md`.
- An agent loop seam: `spec.loop` names the plugin that runs an agent's tasks. Absent, the kernel main loop runs them exactly as before (a recorded two-turn run is compared byte for byte in a test). Present, a task goes to an `agent_loop` plugin, so MAS Lab can front another team's agent harness or run it in a lab experiment, keeping the A2A listener, the Controls and the events at the boundary. Two loops ship: `stdio-harness` (an allow-listed absolute command, no shell, an explicit environment, deadlines and size caps, line or JSON-RPC framing) and `a2a-harness` (a remote A2A agent through an `agent_comm` link). Controls judge each task as a `loop:<id>` tool call at the boundary; a third-party harness has no per-tool control. Honoured by `mas-ctl serve` and the lab runner for a standalone agent. The native `execution_start` event carries `loop` when one other than the kernel loop took the turn. See `docs/references/agent-loop.md`.
- A production hardening profile. `spec.hardening.profile: production` in a Flavour makes a session refuse to start when a named check fails: a listener that verifies no caller, TLS checks off, plain http to a remote host, HITL auto-approve, a replaying LLM cache, tool retry that is not idempotent, a wildcard MCP tool list, a message cap over the shared limit, no ingress governance. `waive: [{check, reason}]` accepts one failure and the report lists it. Omitted, nothing runs and no session changes. `mas-ctl hardening list` and `mas-ctl hardening check MANIFEST [--profile production] [--json]` list and run the checks (advisory by default), `mas-ctl validate --profile production` runs them over files, and the `gov_hardening_profile` governance plugin records the report at session start and blocks a tool call to a host outside `allowed_hosts`. An A2A row can verify callers with `a2a.admission.callers`, and a conversation is then keyed by (caller, `contextId`): before, a second caller that knew a `contextId` joined the first caller's conversation. Text a peer or server sent is cleaned (control characters dropped, 256 characters at most) wherever an A2A, SLIM, HTTP or MCP error or log line quotes it. The bundled `prod` Flavour selects the production posture and attaches the `with-hardened` Control to every agent; `local` and the default are unchanged, and a deployment overrides single checks with `waive`, reported in the admission log. See `docs/references/hardening.md`.
- `FigureStep`, the base class of every plot step: shared `theme` (`dark` for live HTML, `light` for file formats), `palette` (`pastel` for live HTML, `okabe-ito` for print), `format`, `labels`, `title`, `subtitle`, `xlabel` and `ylabel`, and `caption`. Each step declares the keys it implements; setting another one logs a warning. Series names come from `legend:` — a `$path` binding into scenario or item metadata, or free text.
- Pipeline context: a step config value that is `$path` binds into experiment / scenario / test / run / artefact / row when the step runs (`title: $experiment.name`, `legend: $scenario.metadata.legend`). Anything else is free text; `$$foo` is a literal `$foo`. The same standalone pipeline file works across experiments. `gather_level` copies missing scope ids onto concatenated frames so later plots can still bind `$scenario.*`.
- Step-level `realtime:` on a pipeline step: `true` folds `on_batch` as records arrive; `false` waits until every input has arrived. It is not a figure `config` key.
- Environment around a run: `environment:` on the experiment, scenario or dataset item (clock, timers, triggers, fixtures). A dataset item overlays timers and triggers on that world; it cannot declare fixtures. Complements `memory_seeds` and `tool_fixtures`; it does not replace them. World actions `http_call`, `clock_advance`, `sleep`, `shell`, `emit`, `fixture_restart`, `fixture_stop`. Control actions `steer`, `inject`, `pause`, `resume`, `checkpoint`, `kill_switch`, `hitl_answer` (`hitl_answer` queues a user turn; it does not resolve a HITL hold). `kill_switch` cancels the in-flight decode and persists with `auto_stop`. Live `threshold_alarm` (quiet in a trigger `do:` list). Artefact `environment` (`traces/environment.jsonl`, stream `custom.environment`, plot `timeline`). Governance observer `environment@v1` always ALLOWs; with no bound port it does not subscribe to transitions. A leftover pidfile is reaped only when its digest still matches; stop, url and clock stay on this run's keys; `start_once` holds a ref. `clock.start` durations compile; unknown `do` types are refused; an empty session id is nobody. Fixture and shell processes drop `MYSQL_PWD` and password URLs without a user. Workers also refuse named actions and recorded replay. A fixture named `scripted-model` is bound as LLMProxy `openai-direct` for that run. Fixtures with the same name at different run keys are separate processes; a command interpolates this run's urls. A scenario can wait on another scenario's checkpoint (`depends_on`, `produce_checkpoints`, `resume_from`). See `docs/manifests/environment.md`.
- Demo UI timeline lane for environment events: wall-time fixture bars, trigger diamonds, and action spans on `custom.environment`. Layout `run-view-environment.yaml`.
- A2A over SLIM is the A2A SDK on the `slimrpc` protocol binding (`slima2a`): the `a2a-rpc` layer, a send layer over `slim`, replaces the `a2a-framing` layer, which sent MAS Lab's own JSON-RPC and so needed a MAS Lab peer on both ends. A peer that speaks A2A over slimrpc can now be reached and can reach a MAS Lab agent. An agent is served by the same SDK request handler as the `a2a` HTTP exposure. A row may name a stack top first: `protocol: a2a+slim` is the chain `[slim, a2a-rpc]`, with the row's node fields as the bottom layer's params and card fields on `a2a-rpc`. `protocol: a2a+grpc` stays the A2A plugin (the gRPC extra), not a stack. `a2a` over HTTP is the `a2a` link of one url, as before; `[http, a2a-framing]` is gone. The `slim` extra moves to `slim-bindings>=3.3.6,<4` and `slima2a==0.9.3`, which holds `a2a-sdk` at 1.2.3 on that extra. The slim link can hand its inbound sessions to a layer above it (`claim_inbound`) when that layer serves a turn; a connect-only agent starts no RPC server. Hop-safe headers ride A2A message metadata and bind on the served turn. A send after the node dropped waits for the reconnect, and the RPC server restarts on it; so it does when the server stops on its own. A send is never repeated after it may have reached the peer. A served turn's sender is the caller the node verified, and the server emits the same received, completed and error events as the slim inbound path.
- A2A over HTTP sends the per-call headers (`traceparent`, `tracestate`, `baggage`) on the JSON-RPC request through the SDK's per-call context, over the row's static `headers` and the hop-safe ambient headers of the sending turn; `delegate_to_*` carries those ambient keys. A framing header such as `host` raises `AgentCommError`. They were dropped before.
- Prompt cache fields on a model row: `prompt_cache_retention` (`in_memory`, `5m`, `24h`, `1h`) and `prompt_cache_breakpoints` (`false`, or `{system, tools, messages}`) next to `prompt_cache_key`. Anthropic and Bedrock mark the system prompt, the last tool and the last user turns (Anthropic by default; Bedrock when the catalog lists the model or the spec sets it); Gemini and Vertex send a `cachedContents/...` key as `cachedContent`; openai, azure, OpenRouter and LiteLLM forward key and retention while hosts that reject unknown fields drop them. Replies report `cached_tokens`, `cache_write_tokens` and `reasoning_tokens` in `usage` for every protocol. See `docs/manifests/llm-prompt-cache.md`.
- Anthropic, Bedrock and Gemini send `temperature` (Anthropic and Bedrock also `top_p` and `top_k`) only when the spec sets it and the model catalog does not mark it unsupported. The catalog gains `thinking_mode` (`none`, `budget`, `level`, `adaptive`, `always_on`), resolves hosted ids (`us.anthropic.claude-…-v1:0`, `…@20260101`) to their model, and has Claude and Gemini 3 entries with context, output limits, sampling support and pricing (figures are curated and to be re-verified).
- `protocol: openresponses` posts [Open Responses](https://www.openresponses.org/) `/responses` through http: typed input items, stateless (`store: false`), `instructions`, flat function tools, `text.format` for structured output, `reasoning` effort, mode and summary, and a reasoning item's `encrypted_content` kept in `provider_state` and replayed with its tool call. Prompt cache key and retention, `cached_tokens` and `reasoning_tokens` follow the same names. Bundled infra: `standard:openresponses`. See `docs/standards/openresponses.md`.
- Every LLM protocol layer lists its `features` in `library.yaml`, and `docs/manifests/llm-providers.md` gives the provider by feature matrix and the field mapping per provider.
- Anthropic, Gemini, Azure, Bedrock, and Vertex ride http the way openai does: `protocol: anthropic` plus a url is `[http, anthropic]`, and the same sugar applies to `gemini`, `azure`, `bedrock`, and `vertex`. Groq, OpenRouter, xAI, LiteLLM, Cerebras, Mistral, vLLM, and Hugging Face inherit the openai chat-completions layer and only change the host and key name (`protocol: groq` is `[http, groq]`). Databricks posts that same body at `/serving-endpoints/{name}/invocations`. Each protocol layer posts through the http transport (plain httpx, no vendor SDK). Azure classic posts `/openai/deployments/{name}/chat/completions` with `api-key`; a host that already ends in `/v1` keeps `/chat/completions`; `proxy.auth: bearer` sends an Entra access token instead. Bedrock posts Converse with a bearer token. Vertex posts generateContent at the project path with a bearer token. The layer reveals `api_key` (a SecretRef) at the request and does not read the environment. Bundled infra: `standard:groq`, `standard:openrouter`, `standard:xai`, `standard:azure`, `standard:bedrock`, `standard:vertex`, `standard:litellm`, `standard:cerebras`, `standard:mistral`, `standard:vllm`, `standard:huggingface`, `standard:databricks`.
- A `structured` wrap layer asks a model for schema-conforming JSON and returns a validated `parsed` object on the existing provider result path. A tool-call turn is left alone. Flavour `bind.llm` `{stack: NAME}` attaches it; omit it and the call is unchanged.
- Thinking on Anthropic, Bedrock, Gemini and Vertex: the `reasoning` block becomes the vendor's thinking request from the catalog `thinking_mode` (`thinking: adaptive` plus `output_config.effort`, a budgeted `thinking`, `thinkingBudget`, or `thinkingLevel`). Signed thinking blocks and Gemini thought signatures of a tool turn travel in a new opaque `provider_state` on the completion, the engine return, the log row (checkpoints keep it) and the assistant tool-call message, and the same layer sends them back with the tool results; a loop that lost them runs with thinking off instead of failing. `provider_state` stays out of observability events and token counts. A failed tool result carries `is_error`, sent as `is_error` (Anthropic), `status: error` (Bedrock) or `{error}` (Gemini). See `docs/manifests/llm-reasoning.md`.
- A server `Retry-After` (`retry-after-ms`, `retry-after`, or a Google `RetryInfo` delay) lengthens the wait before the next try; a hint above `max_retry_after_s` (default 60) ends the retries. `honor_retry_after` and `max_retry_after_s` join the retry policy. A prompt too long for the model fails once with code `CONTEXT_LENGTH_EXCEEDED` and is never retried.
- CI: `.github/python-support.json` lists the supported Pythons (3.11 to 3.14). Pull requests run one version, 3.14 (the default); the old daily `nightly.yml` is replaced by a weekly protocol-conformance run (`weekly.yml`); every version runs weekly and before a release (`python-matrix.yml`), and a failure blocks the PyPI upload. A free-threaded 3.14t job runs the components that install on it, with the GIL forced off, and reports without blocking. `setup-mas` pins and checks the interpreter. `library-kg` and `library-telemetry` now declare `requires-python >=3.11` like every other package. See `docs/python-support.md`.
- CI: `docker-check.yml` builds the UI and backend images from scratch, starts the stack and checks that the API and the UI answer (`task docker-smoke`). It runs weekly (with a scan for fixable critical vulnerabilities, and one tracking issue on failure), on a pull request that changes `docker/`, and before a release publishes the images, which it blocks on failure. It pushes nothing. It found two faults in the backend image: the build failed because the root package's `README.md` was not copied (since the meta-package, #215), and every new container ran `uv run`, which installed the dev dependency group again at start. The image now copies the file and starts with `uv run --no-sync`. It also installs from `uv.lock` (`uv sync --locked`), the UI image pins Yarn 4 in `ui/package.json` (`packageManager`) so Corepack no longer gives Yarn 1, which ignored the Yarn 4 lock file, a `.dockerignore` keeps environments, caches and `.env` files out of the build context, and `ui/yarn.lock` takes the one entry (the `resolve` compat patch hash) that Yarn 4.18.1 writes differently, so `yarn install --immutable` passes.
- CI: `dependency-watch.yml` runs weekly and opens one issue per direct dependency that has a newer minor or major release than `uv.lock` (or one outside our version range), updates it when a newer release appears and closes it when the lock catches up (`scripts/dependency_watch.py`). `scheduled-report.yml` opens, or comments on, one issue when a scheduled `Python matrix`, `Weekly` or `Dependency watch` run fails, and closes it when a later run passes. Those runs install without the lock, so a failure is usually a new upstream release.
- Dependencies: `uv.lock` moves 18 direct dependencies to their newest release within the same major version (among them `mcp` 2.3, `pydantic` 2.14, `fastapi` 0.165, `pandas` 3.1, `deepeval` 4.3, `google-adk` 2.15, `pytest` 9.2). The newer `openai`, `huggingface-hub`, `pyarrow`, `httpx`, `ioc-scope-norm` and `ruff` follow in their own changes; `a2a-sdk` waits for a `slima2a` release. The pytest configs set `asyncio_default_fixture_loop_scope = "function"` (pytest-asyncio 1.5 warns when it is unset).
- Dependencies: `uv.lock` moves `ioc-scope-norm` to 1.2.0.
- Dependencies: `uv.lock` moves `httpx` to 0.29.0.
- Dependencies: `uv.lock` moves `pyarrow` to 26.0.1.
- Dependencies: `uv.lock` moves `ruff` to 0.17.6. CI installs the newest ruff already; run `ruff format` on the files you change, 0.17 formats some files differently from 0.15.
- Dependencies: `uv.lock` moves `openai` to 3.60.0, with `langchain-openai` 1.6, `llama-index-llms-openai` 0.9 and `jiter` 0.19. The OpenAI client of `library-standard` (with and without a key) works unchanged.
- Dependencies: `uv.lock` moves `huggingface-hub` to 2.5.0 and `click` to 8.5.1. `deepeval` declares `click<8.4.0`, which `huggingface-hub` 2 cannot accept (it needs `click>=8.4.2`), so `[tool.uv] override-dependencies` lifts that cap until `deepeval` does. Tests accept Click 8.5's wording of an unknown option.
- Dependencies: `uv.lock` moves `a2a-sdk` to 1.3.1. `slima2a` 0.9.3, its newest release, pins `a2a-sdk==1.2.3`; `override-dependencies` lifts that pin, and the `library-ioa` suite (the slimrpc binding included) passes on 1.3.1. Drop the override when `slima2a` ships its own.
- KG: `categories` selects the opt-in classes of the native fold. The default output holds the core classes only (`Session`, `MASCall`, `AgentCall`, `LLMCall`, `ToolCall`, `ProcessingCall`, `State`, `Transition` and the `MAS` / `Agent` / `LLM` / `Tool` / `Processing` catalog). `capabilities` adds `Skill`, `SkillCall`, `Memory`, `MemoryCall` and `RAGQuery`; `annotations` adds `CallAnnotation`, `GovernanceEvent` and `ContextContribution` with their `annotates` edges; `worker` adds `Worker` and `runsOn`; `thinking` adds `ThinkingCall` and `hasThinkingCall`, mapped from `thinking_start` / `thinking_end` (`call_id` `<llm_call_id>#think`, `parent_call_id` the LLM call, States from `state_in` / `state_out`). `all` enables every category. A list or a comma-separated string; an unknown name is an error. Events of a disabled category are dropped by class, in the batch and the realtime fold alike, so the core graph is the same with or without them. `usesMemory` and `usesSkill` link an agent to the `Memory` and `Skill` it calls, as `norm` does. `norm` has no category gate: it maps every span it is given, so on the OTel path the gate is the observe-sdk's per-category switches.
- Telemetry: the `observe_sdk` profile copies the native explicit dataflow onto the spans as `ioa_observe.state.input.id`, `ioa_observe.state.input.content`, `ioa_observe.state.output.id` and `ioa_observe.state.output.content`, on agent, chat, tool and processing spans and on `session.end`. A join input id is the JSON list of its member ids. Nothing is inferred; a missing field gives no attribute.
- Thinking is emitted as it happens: the runtime reports the reasoning interval of an LLM call through `record_llm_thinking` (`ObsEventKind.LLM_THINKING`). The start is the first reasoning delta (`reasoning`, `reasoning_content`, `thinking`, `reasoning_details`, or a `<think>` block), the end the first answer or tool-call delta (or a closing tag, or the end of the stream), each with the time it arrived. A response that returns its reasoning only in the final message is a zero-length interval at the time it was received; a reasoning token count alone is no interval. Native `thinking_start` / `thinking_end`: `call_id` `<llm_call_id>#think`, `parent_call_id` the LLM call, `state_in` / `state_in_content` the LLM call's prompt State, `state_out` `<llm_call_id>#think#0`, `state_out_content` (end) the reasoning text. The converter maps the pair to a `{agent}.thinking` span under the `*.chat` span.
- `llm_call_start` carries `reasoning_effort`; the `*.chat` span carries `gen_ai.request.reasoning_effort` and `gen_ai.usage.reasoning_tokens` (from `completion_tokens_details.reasoning_tokens`).
- Telemetry realtime: the converter builds each runtime event with the ioa-observe SDK's own `RuntimeEvent` (validated against the SDK's required attributes, `snapshot.version` counted per session, `event.id` from `identify_runtime_event`, severity INFO) and needs `ioa-observe-sdk>=1.1.2`. `JSONLineFileLogExporter` implements `force_flush`, which current OpenTelemetry requires.
- Telemetry realtime: the runtime events are OTel LogRecords shaped as the ioa-observe SDK emits them (`topology.node.*`, `tool.*`, `llm.*`, with `event.id`, `agent.name`, `tool.name` / `tool.type`, `llm.name` / `llm.call.id`, `span.id`, `trace.id`, `ioa_observe.agent.span_id`, ...), written to `<spans stem>_runtime_events.jsonl` and to OTLP `/v1/logs`. A SCOPE norm that reads realtime events can fold them; the released one does not yet.
- Native memory calls name their store (`memory_name`, `memory_type`): a MEMORY_OP that names none uses the issuing agent's working memory, `<agent_id>.working_memory`.
- Native `events.jsonl` records carry explicit dataflow State identity: `state_in` / `state_out` ids (`{exec_call_id}#{n}`, per visit) and `state_in_content` / `state_out_content` on LLM, tool, memory and context-assembly calls, agent start and end, and parallel group joins. Additive; nothing reads them yet.
- A `health_probe` layer checks ahead of the model's next call that what the spec marks probeable still answers: a tool with a `probe`, a peer with `probe: true` in `spec.communication.peers` (an A2A link fetches the remote agent card afresh). A failing target is taken out of the running spec and put back when its probe passes. It acts where the circuit breaker only reacts.
- Write a new tool as `async def on_execute_tool` (or `async def execute`). That one method is enough; the engine awaits it. A `def on_execute_tool` still works: the engine may run it in a worker thread. `on_aexecute_tool` still wins when present. The sync path finishes an async tool instead of returning a coroutine. Calling `call_tool` from a running loop raises; use `acall_tool`.
- `gov_no_undeclared_peer` BLOCKs leftover `delegate_to_*` to a dest not in this agent's `delegates_to`. A user tool named `send` or a declared `delegate_to_<x>` tool is left alone. `with-hardened` names it. Send itself does not refuse.
- openai and mcp ride http: `protocol: openai` plus a url is `[http, openai]`;
  `protocol: mcp` plus a url is `[http, mcp]`. The openai plugin is the
  chat-completions layer; the MCP client is the tool layer. The provider the
  engine sees sits on top.
- A `kind: Stack` infra row names those layers. Flavour `bind.llm` as `{stack: NAME}`
  puts that stack on llm calls the way `bind.agent_comm` puts send on a chain.
  `bind.tools` is wrap layers (retry, impair) on tool calls; `http` and `mcp`
  belong on the tool-server row. `bind.agents.<id>.llm` /
  `bind.agents.<id>.tools` pick that agent's stack.
- Provider cache is the `llm_cache` layer around openai, not a second
  chat-keyed wrapper.
- `mas-ctl infra show` prints the sugar as the real steps. `--connect NAME=mcp://...`
  is unchanged.

- KG: the OTel path runs on the released SCOPE norm and ontology and still completes and aligns its graph (`otel_completion`, `align_graph`); the State synthesis it needs is `core/otel_state_synthesis.py`. The realtime runtime events are exported but not folded into the KG until SCOPE reads them.
- KG: the OTel pipelines are one `normalize_otel` step; `mas-lab kg otel-to-kg` keeps `--run-id`, `--output-dir` and `--dry-run`.
- KG: `CONTAINMENT_EDGE_TYPES` moves to `core/compare.py`.
- KG: both folds name calls alike: agent id, model name, tool name, processing name, skill name, memory name; an annotation is named by its kind.
- KG: `compare_trajectories(events, categories, realtime)` replaces `compare_native_and_otel`. With a SCOPE that has the new changes, native fold and norm are identical on the delegation, categories, trip-planner and (realtime) cut-off fixtures.
- Telemetry: governance and checkpoint brackets are ProcessingCalls with `parent_call_id`, `checked_call_id` and the State they read.
- Telemetry: `session.end` is written only on `mas_call_end` and carries `execution.success`; a cut-off session stays open.
- Telemetry realtime: `topology.session.started` / `.completed` for the session; every `*.started` record carries its span's attributes.
- Telemetry: an annotation is one point span whose `mas.annotation.content` is the record's payload; `user_response` is not exported; no defaulted memory type, durable backend or context source.

### Changed

- Trip-planner agents pin `model: any` instead of a hosted model id.
- `model: any` inherits infra `models.defaults.llm`, then `mappings.default`, before workspace `config.yaml`.
- `mas-ctl run-mas --model ID` remaps every agent for that run.
- A part list is shown and hashed as text or JSON, not as a Python repr.
- A SLIM create-app failure is `slim binding error` and does not quote the bindings.
- Keep one append handle per `events.jsonl` and stream log; emit or publish after close raises. See `docs/references/lab-throughput.md`.
- Serialize a stream event once; `follow_worker` fetches only new log bytes; `reset_channel` restores the previous log. See `docs/references/lab-throughput.md`.
- Cache parsed YAML by path and content hash for a lab batch, and memoize installed library roots. See `docs/references/lab-throughput.md`.
- Run each MAS in a spawn child (`executor.worker_processes`); a step must declare `worker_safe`; a dead worker or a duplicate `job_id` is one error row. See `docs/references/lab-throughput.md`.
- Put A2A gRPC in extra `a2a-grpc` of `mas-lab-library-ioa`; `a2a.grpc_port` is served only by `mas-ctl serve`; importing the runtime, the lab, and the default A2A plugin does not import `grpc`.
- `service_start` and `service_stop` share one process manager, so a started service actually stops. `keep_running: true` leaves it up after the level ends.
- Ingress TOOL_RESULT now carries `tool_name`, so an environment trigger can match the tool.

- The runtime is async end to end: the driver, engines, call layers, LLM providers, context assembly, tool dispatch, send, delegation, spawn, the inbound serve chain and the session turn are awaited on one event loop. Write new plugins as `async def` (`achat_completion`, `asend`, `ainvoke`, `acall`, `on_execute_tool`); see [Writing plugins](docs/references/async-plugins.md).
- Sync plugins keep working. A plugin that only has the sync method (`chat_completion`, `send`, `invoke`, `call`, a `def` tool or hook) runs on worker threads, and the runtime logs one warning per class naming the async method to write. `engine.sync_threads` in the RuntimeEngine manifest sets how many threads they share (default 1).
- A non-async caller uses `SessionController.run_turn`, `feed` or `submit_hitl`; each runs the async implementation on its own loop and raises inside a running loop. The helper loop thread of the sync tool path is gone.
- The HTTP layer and the A2A client keep one async client per event loop, so connections are reused across sends. The A2A client also keeps the agent card instead of fetching it on every send. `A2AClient.asend_message` and `aget_agent_card` replace the sync methods.
- A per-agent turn lock, `TurnGuard`, is taken with `async with guard.ahold()` and is re-entrant along one call chain. `ChainHandles.turn_lock` returns one.
- The test helpers `check_layer`, `check_transport` and `check_agent_comm` are coroutines; `check_agent_comm_async` is folded into `check_agent_comm`.
- An agent carries its own view of the MAS. mas-ctl compiles the MAS manifest into each agent's `spec.communication.peers` (its next hops). The runtime reads only the agent's spec and never the MAS workflow; the agent no longer receives `spec.workflow`, so an agent can run alone with only its next hops. An agent run alone (`chat`, `tui`, `serve`) reaches those peers through the Flavour's `bind.agents.<peer>` (a chain or an endpoint row), so it needs no MAS manifest.
- A peer is a running-spec entry like a tool. `disable_peer` / `enable_peer` (control methods, `RunningSpecPort`) mark it `enabled: false`; the offered `delegate_to_*` tools and a send then skip it, and the circuit breaker keeps one circuit per peer (`peer:<id>`), takes a failing peer away and offers it again after `reset_timeout_s`.
- `gov_no_undeclared_peer` and `gov_no_undeclared_tool` read the running spec as well as the declared one. A call is blocked as undeclared (never in the spec) or as declared but unavailable (switched off right now), and the model is told which.
- Native KG fold (`mas.library.kg`): the events-to-graph mapping is plain, stateless and order-agnostic. Each event maps to nodes and edges by itself with ontology names (`hasAgentCall`, `hasLLMCall`, `hasToolCall`, `hasProcessingCall`, `belongsToMASCall`, `executes*`, `hasInitialState`, `hasFinalState`, `hasState`, `inputTo`, `leadsTo`, `correspondsToTransition`, `representsExecution`); ids are deterministic from the event, so permuting the events gives the same graph and `realtime=True` equals the batch fold. States and Transitions come only from the `state_in` / `state_out` fields (a join lists several input States; the Session and the MASCall share the boundary States of `mas_call_end`). Containment is what the records name. `align_graph` is no longer applied to the native graph.
- Native KG fold: an `AgentCall` is contained by the MASCall of its session (`hasAgentCall` / `belongsToMASCall`), a delegated visit too; a `delegate_to_*` tool call is an ordinary `ToolCall` and the callee an ordinary `AgentCall`. A call that never ended keeps no `endTime` and no `success`. `process_event` returns the nodes and edges the event contributes.
- Native KG fold inference removed: timestamp-enclosure containment, the sibling State chain and `(no content recorded)` placeholder States, rendered agent outputs (`outputParts`, `outputContent`) and tool-use completions from sibling calls, resumed visits and `delegate_to_*` rewriting (`rewrite_tool_delegation`), routing-derived parents, the `parentCallId` backfill, the cut-off of unfinished calls at the last event, the `ThinkingCall` inferred from the call's duration (the `thinking` category maps an explicit `thinking_start` / `thinking_end` interval instead) and the legacy edge names `contains`, `hasCall`, `realizes`, `fromState`, `toState`.
- Telemetry: a `delegate_to_*` tool call is an ordinary `*.tool` span of the caller, and the callee's visit an ordinary `*.agent` span. The span tree no longer splits the caller's visit around a delegation or emits a resume visit. The agent's output is its final State, not the `user_response` text.
- Native `events.jsonl` has a delegate and a reply processing pair for each delegated visit, on the caller: `delegate` before the callee starts and `reply` after it ends, linked to the delegating tool call by `call_id` `{tool_call_id}:delegate` / `:reply`. A root visit gets neither. Parallel groups have one real `aggregate` processing pair at the group end. The fork and the wait / resume, parallel fork and aggregation ProcessingCalls are gone; their plain marker records stay. Context assembly ends at its start instant (no fabricated span, no `synthetic` flag).
- Telemetry (`observe_sdk`): span names follow norm's suffixes: every CallAnnotation is `{agent}.annotation` (the kind stays in `mas.annotation.kind`), `infrastructure_info` is `{agent}.worker`, a MemoryCall is `{agent}.memory`. Skill, memory and RAG spans carry `ioa_observe.agent.span_id`. `mas.memory.operation` uses the ontology vocabulary (`store`, `retrieve`; a RAG query is `retrieve`), and a memory write closes with its output (what it stored when it reports nothing back). A `*.context` span names the LLM span it was contributed to in `ioa_observe.annotates.span_id`. Governance points carry `mas.governance.decision_type` whenever the record states a decision (`decision_type`, `decision`, `outcome`, a HITL `resolution`) and `mas.governance.policy_name`; check intervals (`governance_authorize_*`, `governance_validate_*`, `obs_wrap_gov_*`, `checkpoint_*`) are `*.processing` spans, with a stated outcome as a `*.governance` point under them.
- Telemetry: a call that never reported its end is not exported (no `mas.status=unfinished`, no end time made up). `session.start` is the `mas_call_start` time, and spans already open when the session id is first learned get it.
- Native records that are not calls name the call running when they happened: boundary ingress/egress, client response, context steer, HITL and governance decisions get the innermost open call as `parent_call_id` (the call itself, never its contract-call wrapper; else the agent visit). Check and hook intervals (`governance_*`, `obs_wrap_*`, `observability_*`) have their own `call_id` and the call they bracket as `parent_call_id`. Context parts are owned by their LLM call. Working-memory mutations (`state_update_*`) are instants.
- `semconv` imports `OBSERVE_ENTITY_*`, `OBSERVE_AGENT_*`, `OBSERVE_SPAN_KIND`, `OBSERVE_WORKFLOW_NAME`, `OBSERVE_STATE_*` and `OBSERVE_PROCESSING_NAME` from `ioa_observe.sdk.utils.const` when the SDK has them, and is the one module holding these names.
- The qa-agent example graphs use the ioc-project scope-ontology URIs.
- `llm_call_start` carries the request: `model`, `messages`, offered tools, `max_tokens`, `temperature`. `llm_call_end` is the return: `output`, `finish_reason`, tokens, `tool_calls`, and `max_tokens` only when the sent cap differs. `model` on `llm_call_end` is no longer read.
- `--cache-read` / `--cache-write` help now says the cache is off until those flags insert the `llm_cache` step. The default pipeline is retry only.
- Samples, bundled libraries, docs and resolved steps write `layer:`, not `middleware:`. `infra show` lists `layer`, and the resolved infra document exposes `pipeline`, so `--override '.infra.spec.pipeline[layer=llm_cache]...'` addresses a step. `llm_cache` params are checked for a `layer:` step as for the old key.
- The `stack_layer` plugin type is gone: the A2A, SLIM and http layer rows register as `layer` (URNs `mas.layer.*`).
- The cache docs describe one LLM cache, the `llm_cache` step. The "built-in engine cache" sections are gone; `MAS_LLM_CACHE_READ` / `_WRITE` and `RuntimeEngine` `cache.read` / `write` insert that step.
- `behavior.delegation_style: none` hides the leftover `delegate_to_*` tools from the LLM. The peers and the send path stay, so a linear, parallel, or single pattern can still send to the next agent.
- Leftover `delegate_to_*` tools shown to the LLM are this agent's `delegates_to`. An empty list means none of those tools. An agent not listed in the workflow shows none. `workflow.entry` only names who receives the user message.

- Native KG fold: emits exactly the SCOPE vocabulary. `library-kg/ontology/extensions/` is deleted (SCOPE now declares `ThinkingCall`, `Skill`, `SkillCall`, `Memory`, `MemoryCall`, `RAGQuery`, `CallAnnotation`, `GovernanceEvent`, `ContextContribution` and `Worker`). A `RAGQuery` is a `MemoryCall` contained by `hasMemoryCall`; memory and RAG calls `executesMemory` a `Memory` named by `memory_name`, else `collection`, else `memory_type`, with `memoryOperation`, `memoryQuery`, `resultCount` and `topK`; a `SkillCall` `executesSkill` a `Skill`. A `ContextContribution` `annotates` its `LLMCall` (replaces `contributesTo`); annotations carry `eventKind`, `eventTime` and a JSON `payload`, governance events `decision`, `policyName`, `decisionReason`, contributions `partId`, `contextSource`, `contributionMechanism`, `tokenEstimate`, `retained`. `infrastructure_info` gives a `Worker` and a `runsOn` edge from its parent call. The fold writes `usesLLM` and `usesTool`, `processingType` on the `Processing` node, and no longer writes the generic `executes` edge (read through RDFS inference) or a `description` copied from the name.
- KG validation (`run_shacl_validation`) passes the SCOPE ontology as `ont_graph`, so shapes that target a superclass (every `ExecutionElement`) now fire: inbound containment, temporal enclosure (a warning) and the Session boundary States. The `test_validate_kg.py` cases for them run in SCOPE vocabulary; the five that encoded MAS Lab rules SCOPE does not have are deleted.
- Native vs OTel equivalence compares the native fold of the events with converter output through `norm.normalize`, with nothing run on either result: calls pair by call id (`mas.call.id`), States by the producer State id, Transitions through their call. `compare_trajectories` returns the remaining differences, and the tests pin exactly that set. The `delegation` and `cut-off` fixtures are regenerated in the explicit State-id format (`tests/fixtures/path_equivalence/build_fixtures.py`). The `categories` fixture (one visit that uses every opt-in category) is compared with the default categories (core classes only) and with `categories=all` against `norm`'s output for every span kind, each with its pinned differences.
- Native KG fold: the timing brackets of a check (`governance_authorize_*`, `governance_validate_*`, `obs_wrap_gov_*`, `checkpoint_*`) are core `ProcessingCall`s, as the converter exports them: the name and `processingType` are the kind without its suffix, the call named in `parent_call_id` contains them (`hasProcessingCall` from an agent visit or MAS call, `containsCall` from an LLM or tool call), and their States come from `state_in` / `state_out` when the records carry them. A `GovernanceEvent` point (`annotations`) exists only for an end record that states a decision (`decision_type`, `decision`, `outcome`, `resolution`) and annotates the bracket. The `call_id` of any other interval pair (`state_update_*`, `wait_state_*`) is its own key, no node: the annotation `annotates` its `parent_call_id`, so every node of the graph is linked in every category set.
- Native KG fold: `reasoningEffort` (from `llm_call_start.reasoning_effort`) and `reasoningTokenCount` (from the usage's `completion_tokens_details.reasoning_tokens`) appear on an `LLMCall` only when the events carry them; no `0` or `""` default is written. The Session id is the one the events carry, also under a hierarchical `a/b/c/d/e` run id (the run id still names the app); the run id is the Session id only when the events carry none.
- Native vs OTel equivalence runs on a live trace with the current emitter (`explicit-events.jsonl.gz`). The pinned differences are the call names, calls the converter does not export because they never ended, and on check brackets: `governance_*` and `checkpoint_*` intervals need the governance export layer, a bracket is contained by its parent call natively and by its owning agent call in `norm`, and `norm` gives a State-less ProcessingCall a State pair and a Transition.
- The tests have no skip: the opt-in dependencies the parity and bench tests need (`ioc-scope-norm`, `mas-lab-library-telemetry`, `mas-lab-component-bench`, the OTLP exporter) are part of the `dev` extras of `library-kg` and `library-telemetry`; a missing trace fixture fails instead of skipping. The reasoning-endpoint tests in `runtime` answer from a fake endpoint (`httpx.MockTransport`) and need no host or key.

### Breaking

#### Secret references

- A manifest holds `{secret: NAME}` or `{secret: {name, key, optional, prefix}}`, never a value. A literal in a secret field or a credential header, and credentials in a URL, are load errors that name the field, never the value.
- `SecretRef` names and keys match `[a-z0-9][a-z0-9._-]{0,127}`; `prefix` is one auth scheme word and a space, or empty.
- `env:` strings and `*_env` keys (`api_key_env`, `secret_env`, `password_env`, `embed_api_key_env`, `otlp_endpoint_env`) are a load error that names the replacement.
- Manifests refuse the `!!set`, `!!omap` and `!!pairs` tags and a document past 100 levels or 100,000 nodes with aliases expanded; a YAML error never quotes the document.
- `standard:openai`, `mas-lab init`, `openai.example.yaml` and the sample workspace write `api_key: {secret: openai}`. Set the key with `mas-ctl secrets set openai`.
- An LLM layer's default secret (`openai`, `anthropic`, ...) goes only to that provider's own endpoint. Any other `api_base` needs an explicit `api_key`; a keyless server (ollama, vllm, litellm) takes `{secret: {name: NAME, optional: true}}`.
- `OPENAI_BASE_URL` / `OPENAI_API_BASE` apply only when the infra `api_base` is empty, and the leaf then needs an explicit `api_key`.
- ClickHouse and Neo4j passwords are declared SecretRefs; none is assumed.
- An override that moves the endpoint of a row holding SecretRefs must restate the credentials.
- A2A `admission.callers` maps a caller name to a SecretRef. The tokens are read on every request, so a rotated token applies without a restart.
- `mas-ctl infra show` prints a SecretRef as name, presence and size. A missing required secret refuses the start.

#### Secret stores

- The default is a file store (`<workspace>/.mas/secrets`, files `0400`, directory `0700`, owner checked, 1 MiB cap). The `env` store (`MAS_SECRET_<NAME>`) is for development only. `--secrets-dir` and `--secret-store file|env` select the store.
- The file store refuses a symlink.
- `mas-ctl secrets init|set|list|import-env` never print a value. `secrets set` reads a hidden prompt or stdin and refuses a value on the command line. `import-env` copies the known provider variables (`HF_TOKEN` as `hf`, ...) into the store.
- Production hardening fails the env store (`secret-store-env`) and a file store with `allow_loose_permissions` (`secret-store-loose-permissions`).
- One secret resolver per process (`set_process_resolver`, `current_resolver`).

#### Host environment

- Library and runtime code no longer read `os.environ`. An entry point calls `mas.runtime.entrypoint.install_host_environment()` once; it keeps declared non-secret keys in `mas.runtime.hostenv` and scrubs the process. An embedding program must make that call first (see `docs/references/secrets.md`).
- Children (shell steps, skill scripts, `docker compose`, MCP stdio servers, lab spawn workers) get `child_env`: an allowlist plus declared keys, not the host environment.
- A proxy, OTLP endpoint or `NEO4J_URI` variable that holds `user:password@host` or a credential parameter stops the entry point.
- `.env` is no longer exported and holds non-secret `MAS_LLM_*` settings only; the shell wins over it. Move keys with `mas-ctl secrets import-env`.
- The `env` of a service, fixture or shell step accepts `{secret: NAME}`, revealed only into that child; a plain value under a provider key name, a `MAS_SECRET_*` name or an installer index variable is refused. A shell step copies service-exported variables with `passthrough`.

#### Network and transport

- `LLM_PROXY_API_BASE` is removed. `standard:llm-proxy` sets `proxy.api_base` itself; change it with an overlay.
- Plain http never carries a secret except to a loopback host; there is no setting to allow it. A remote A2A peer needs https.
- A secret header goes only to the origin of the row's `url` (an A2A row may list `allowed_origins`). No redirect is followed with a secret outside that origin.
- A request that carries a secret to a loopback host ignores the environment's proxy settings.
- A failure with an HTTP response says `<Type>: HTTP <status>`; the body, the provider's message and its request id are never shown. A failed A2A call names a fixed reason and the JSON-RPC code. A tool server's own JSON-RPC error stays the tool result.
- A ClickHouse connection or query error names the error class and the HTTP status, never the server's answer.

#### Lab and docker

- `mas-lab --secrets-dir` and `--secret-store`. One secret store per lab process; the controller daemon serves the store it started with and refuses a job for another store.
- The `mas-lab telemetry` ClickHouse commands no longer take `--password`; they read the `password` ref of the user connection.
- One ClickHouse client (`clickhouse_http`, stdlib HTTP): the `clickhouse` extra, `clickhouse-connect`, `collector.dump_spans`, `list_apps` and `run_dump_spans` are removed; read spans with `clickhouse_http.fetch_spans` or `OtelSpanSet.fetch_from_clickhouse(conn, key, ...)`. `mas-lab telemetry list-apps` is removed (use `apps list`); `dump` is core's (`--by run`, `--app-name`); `push` and `verify` are library-telemetry's.
- `mas-lab otel` is removed; use `mas-lab telemetry`. The `mas.lab.telemetry` re-export package is removed; import `mas.library.telemetry.collector` (`push_file`, `convert_file_to_otlp_jsonl`) or `mas.library.telemetry.verification`.
- A scripted-model fixture is keyless: its proxy row names the optional secret `lab`, so a fixture lab runs with an empty store.
- The controller HTTP app is a factory: run `uvicorn --factory mas.lab.controller.fastapi_app:served_app`; the module-level `app` is removed.
- Controller run requests (`run-mas`, `experiment/run`, `/api/commands`) no longer take `pre` shell steps, and the demo UI no longer sends a layout node's `pre`.
- Docker: compose no longer uses `env_file`, and containers get only the variables `compose.yaml` lists. The secret store lives on the mounted workspace, the user config mount moved from `/root/.config/mas` to `/config/mas`, and the container runs as the owner of the workspace. After upgrading from an older image that wrote `docker/data` as root, run `sudo chown -R $USER docker/data` once (or the folder `MAS_DATA_MOUNT` names).

#### Other

- `EngineToolContract.claims` takes the turn context: `claims(tool_name, *, ctx=None)`. A custom engine tool that defines `claims(tool_name)` must accept `ctx`.
- The runtime names no layer and ships no pipeline data: default steps, the `spec.control` bridge keys and the response-store layer come from attributes on library rows (`default_steps`, `control_key`, `retry_overlay`, `stores_llm_responses`). The fallback `openai` default protocol and the `mock` non-protocol name are gone; `protocol: mock` is no longer read as the default. `RetryPolicy` and the retry loop moved to `mas.library.standard.lib.retry`; `ReliabilitySettings` is gone (the `spec.control` keys are checked by the layer that answers to them). `--connect` / `--listen` schemes come from the protocol plugin's row (`protocol_name`, `url_schemes`, `connect_as`).
- `retry` and `circuit_breaker` with `per: all` on the shared engine call raise at install; they never saw a failure there. A non-idempotent tool is no longer retried on a connect error either.
- The `stack_layer` plugin type is gone (never used): register the layer as `layer`.
- The step key is `layer:`. Resolved steps no longer carry `middleware`, and the resolved infra document exposes `pipeline`; `--override` addresses written `spec.interceptors[middleware=X]` still resolve, with a warning.
- An agent's next hops come from `spec.communication.peers`, which mas-ctl compiles from the MAS workflow. An agent manifest that carries `spec.workflow` and is run without mas-ctl no longer gets peers from it: declare `spec.communication.peers`.
- KG: removed `ParallelGroup`, `Branch`, `TaskCall`, `Run` and `Application` nodes, the `application_node` option (and `--application-node`), and the edges `hasRAGQuery`, `contributesTo`, `derivedFrom`, `invokesSkill` and `hasSession`. `parallel_group_*` records map to nothing and `branch_*` is no longer a known kind; a task is a `MASCall` (`mas_call_*`).
- KG: the `fill_synthesized_processing_defaults` and `allow_heuristics` parameters (and `--fill-synthesized-processing-defaults`) are removed; they gated nothing.
- KG: the `include_infrastructure`, `include_trajectory`, `include_provenance`, `include_governance`, `include_annotation` and `include_native_extensions` options (and their `--include-*` flags, the `LAYER_KINDS` table and `layer_skip_kinds`) are replaced by one option, `categories` (`--categories` on the CLI, `categories:` on the `normalize_events` step). There is no alias of the old names.
- Telemetry: `rewrite_tool_delegation` is removed (the converter and replay parameter, `--rewrite-tool-delegation` on `convert`, the `otel` plugin option). The converter no longer writes `ioa_observe.agent.previous` or `ioa_observe.handoff.source.*`, and no longer writes placeholder or `input:<agent>:` / `output:<agent>:` values for an empty input or output.
- Telemetry: `MasOtelConverter.flush_open_spans`, `UNFINISHED_STATUS`, `SpanIdReuse` and the `id_generator` argument are removed; realtime takes an `event_logger` (an OTel Logger), and `realtime=True` without one is an error. Realtime signals are no longer spans. `ThinkTagStreamFilter` is replaced by `ThinkTagSplitter` (returns answer and reasoning pieces).
- Native: the `rag_query_*` pairs made from RAG context parts (`synthetic: true`) are gone; a RAGQuery comes only from a real retrieval boundary.
- Code names the ontology SCOPE (`scope_models`, `ensure_scope_topology`, `scope_default`, `SCOPE_ONTOLOGY_EDITABLE`).
- A pattern's next hop is this agent's `delegates_to`. The old fallbacks (`workflow.participants`, every other node, the agency list) are gone, and an agent with no `delegates_to` has no next hop (the pattern logs a warning and ends the turn). `behavior.delegation_style` does not affect a pattern's next hop.
- `send` no longer refuses a target outside `delegates_to`; the model can only call peers that are offered, and `gov_no_undeclared_peer` (in `with-hardened`) blocks the rest. It does nothing when the kernel has no agent id.
- LLM answers are stored only by the `llm_cache` infra step. `--cache-read` /
  `--cache-write` / `--cache-read-only` turn that step on or change its flags.
  The old provider wrap on the chat path is gone. A cache file written by that
  wrap may not hit. Default read and write stay off until you turn them on.
- `default_pipeline` in the user config attaches middleware when the workspace
  lists none, the same way `default_infra` attaches an LLM endpoint.
- `with-hardened` is one Control, written once for every agent you deploy: pass it with
  `--control pkg://mas.library.standard/controls/with-hardened.yaml` (or attach it from a Flavour with `agents: $all`).
  The `with-hardened` overlay is gone. It had set `design_pattern.params.max_steps: 512` (set it in the agent or a
  RuntimeEngine manifest). Retry defaults to 4 LLM and 2 tool attempts as documented pipeline steps.
  The circuit breaker is `standard:llm-proxy-hardened` (and `standard:tool-server-hardened`), not this Control.
  `-o openclaw` no longer attaches governance: its governance is the Control of the same name.
  `observability-native.yaml` moved from the overlays directory to `controls/` and is passed with `--control`.
- Control `spec.observability` and `spec.governance` are sets of plugins. Matching
  Controls union by plugin id; a later Control's config for the same id wins.
  A Control that names the same plugin id twice is refused. Overlay `$op.add`
  replaces the same id. Governance plugins that attach to the same transition
  run in `priority` order (higher first, default 0). Attach does not copy those
  lists onto the agent.
  Overlay patches that set them target `kind: Control`. The shipped HITL Controls
  (Tutorials 1 and 14, `hitl-on-tool`) and `observability-native` are `kind: Control`
  files in `controls/` directories, passed with `--control` or attached by a Flavour.
  A plugin `priority` must be an integer; any other value is refused at load and by `mas-ctl validate`
  instead of counting as 0.
  `openclaw` keeps its other patches. A tool that loaded `with-hardened` or `openclaw` governance as an
  Overlay patch must read the Control instead.
- Call ceilings are the new `budget` governance plugin (`max_llm_calls`, `max_tool_calls`; it TERMINATEs the run at
  the cap), named in a Control `spec.governance`. A Control has no `budget` key. Agent `spec.budget` is deprecated
  and still enforced. The `with-hardened` ceilings are in its Control.
- A Control lists `observability` and `governance` plugins only. Every item in a Control list is looked up by
  its name among the plugin types that list takes, and is refused when it is unknown, ambiguous within those types,
  or of another type. Delay, drop, fail, corrupt and replay are not Control plugins: they belong on the infra
  pipelines with retry and the circuit breaker. `spec.impair`, `spec.plugins`,
  and `spec.control` on a Control are leftover and refused. Agent `spec.control.retry` and
  `.circuit_breaker` still apply (deprecated, one warning) and become pipeline steps.
- A Flavour `spec.control` row takes `settings`, merged over the named plugins of the Control it attaches, so one
  Control file gives different settings to different agents. The same file on the same agents with the same settings
  is one attachment.
- Plugin names: matching is exact (the registry no longer matches the end of a URN), a name has no `.`, and two
  plugins of one type cannot answer to the same name. Aliases that were only another way to say the same thing
  (`analyst`, `planner`, `linear`, `rate_limiter`, `chaos_lite`, ...) move to `deprecated_aliases` in `aliases.yaml`:
  they still resolve, with a one-time warning naming the replacement. `name@version` and the bare shortcut stay.
- The debugger is the `gdb` governance plugin, named in a Control; `debug_script` and `gov_debug_script` are
  deprecated aliases. `spec.debug`, the workspace `plugins:` list, `lab.enable_plugins`, `runtime_plugins.py` and
  `workspace_plugins.py` are removed; `mas-ctl chat --debug-script` writes a Control that names the plugin. A
  checkpoint store is chosen by `spec.checkpoint.storage`.
- Each leftover Agent list (`spec.observability`, `spec.governance`) is deprecated and still
  applied when no matching Control names that list; a Control that names only observability no longer
  drops the agent's governance. Leftover Flavour
  `observability` is unread; it was a working fallback in 0.2.0. Name the event
  plugin in a Control observability set the Flavour attaches, or use `--events*`.
  A run that sets none still records native events.
- The bundled `mcp` flavour is removed. It set only `tools.exposure_protocol`,
  a key nothing reads, so `--flavour mcp` never exposed tools; it now fails as
  an unknown flavour. There is no replacement: tool exposure is configured
  through infra.
- Every entry point refuses, before it runs, an agent-keyed Application row
  with no `protocol` or no `url`; such a row was ignored or failed when the
  session wired it.
- `agent_comm/stack` no longer forwards unknown attribute names to its
  layers. It reports `agent_id`, `plugin_id` and `endpoint` from its bottom
  link, and `fabric_id`; a `BoundLayer` above it sees `send`, `asend`,
  `capabilities` and that identity of the layer below.
- Infra middleware writes `for` (`llm` / `tool`) and `per` (`all` /
  `destination`). Bundle entries write `wraps` for the slots they cover.
  `applies_to`, `interceptors`, `pipeline` (on a bundle list), and
  workspace `infra_interceptors` still load and warn; mixing an old key
  with its new name in one mapping is an error.
- Two `LLMProxy` files with the same `metadata.name`: the later ref replaces
  the earlier leaf (connection, `models.allowed`, mappings, and that leaf's
  steps). A different `api_base` on the same name is no longer an error.
- With several LLMProxy leaves, a model none of them claims is an error.
  Engine build requires every live leaf's `api_key`, including a leaf
  the run never calls.
- The LLM cache key now includes the leaf name, model, and endpoint. A
  cache written on this branch will not hit after the leaf's `api_base`
  changes. Entries written before still hit when only one leaf is
  configured. `trace_cache_portable` does not cover this key.
- Infra middleware plugins must define
  `wrap(inner, params, *, call_kinds=)`. The old constructor fallback
  `plugin_cls(inner=..., **params)` is gone.
- `LiveLlmEngine.install_infra_pipeline` only wraps `per: all` steps.
  A destination step (scheduler, fault) passed there is an error.
- Native→KG default output is the SCOPE core set: RAG / memory / skill kinds
  and `ThinkingCall` are opt-in categories (`categories`, default none). `all_attributes=False` keeps only keys the installed SCOPE
  models emit (`KGNode` / `KGEdge.to_json`). `callsAgent` and `usesTool`
  are not emitted until A2A / MCP observability lands.
- KG ontology dependency is SCOPE (`ioc-scope-ontology` from
  PyPI, import `scope_ontology`). The OTel extra installs `norm` from PyPI
  as `ioc-scope-norm`.
- `compare_kg` `strict` defaults true: extra node types, edge types, and
  attribute keys on the candidate fail. `strict_nodes`, `strict_edges`,
  `strict_node_attributes`, and `strict_edge_attributes` override one
  axis. `element_level_diff` (raw ids) is reported and does not decide
  `passed`.

### Deprecated

- Agent `spec.budget` (`max_llm_calls`, `max_tool_calls`). It still applies with the same answers and texts, counted on the session `accounting` map. Name `budget@v1` on a Control instead. The field goes in a later major version once no shipped overlay still sets it.
- The `llm_provider` kind `cache` (`CacheLLMProvider`) warns once. Use the `llm_cache` layer; [llm-cache.md](docs/manifests/llm-cache.md#deprecated-the-cache-provider-kind) shows the move. A file recorded with the old class must be recorded again. It goes in the next release.

### Fixed

- `mas-ctl run-mas` and the lab runner build each agent from the infra the Flavour bound (its `bind.llm` and `bind.tools` stacks and any identity step), not the infra as the compose step resolved it before the Flavour was applied. A protocol-role layer on a tool-server row's `pipeline` is applied as a tool layer, so the identity layer's MCP session hook is installed and a refusal on a tool call reaches the model as its closed class, not `Connection closed`.
- A delegation inside `mas-ctl run-mas` no longer stops with "a sync call cannot wait for async work inside a running event loop": the in-process bus delivers the transport message to the target agent with `await`, not with a sync call from the sender's running loop (`CommBus.asend`, `CommEndpoint.adeliver`).
- A remote A2A task that failed, was rejected or was canceled (also in a streamed status update) raises a value-free `AgentCommError` ("remote A2A task failed") instead of returning the task dump as the reply; the peer's own error text is not carried.
- The reply text of an A2A task is read from its artifacts, else from its status message; a streamed reply is the text of its artifact updates, not a dump of the closing status update.
- A refused MCP connection reaches the caller as its real error (`ConnectionRefusedError`, ...) instead of "unhandled errors in a TaskGroup".
- A lab run of an agent whose manifest (or a Control) lists a `native` observability entry writes the run's `traces/events.jsonl`: the entry used to build its own sink at its default path next to the manifest, so the run had no events file (seen with `native: transport: defaults: enabled: false`, and with it on). Turning transport observability off removes only the `transport.*` events; `docs/references/transport-observability.md` states it.
- A tool-provider registry pass asks each provider for its tools once however many names route to it: a provider serving N tools was listed N times per pass, and a refused listing was refused N times.
- MCP tool discovery is cached again for servers that send no `ttlMs`: the SDK result filled the absent field with `0`, which the client read as "do not cache", so every routed tool name listed the server again (about 28 `tools/list` requests per tool call in a lab run). Such a list is kept for 60 s (`DEFAULT_LIST_TTL_MS`); a `notifications/tools/list_changed`, a failed tool call or closing a held session drops it earlier, and a listing that was in flight when the list changed is not stored. A caller gets a copy of the cached list.
- A lab batch that raises or is interrupted (`Ctrl+C`) no longer leaves its services running or skips its `post` steps: the services started for the batch are stopped (including when writing the results file fails), the batch is marked failed (the `post` steps do not run over partial output), and the original exception is re-raised. A cancelled task still cancels after that mark is written.
- The first run of an arm no longer deadlocks on imports (`deadlock detected by _ModuleLock`, reproduced with threads importing the `library_ioa.plugins.mcp` modules, and with the A2A SDK against `grpc`): before any run starts, the batch imports every installed plugin module once, on one thread (`mas.runtime.registry.preload`); the controller startup does the same (a spawn worker runs one job at a time and is not preloaded), and both also import the `mas.runtime` and `mas.ctl` packages (`mas.ctl.preload`), whose modules import each other in cycles. The telemetry (`ioa_observe`) and KG handler modules are listed under `warm:` too. A plugin lists the modules it imports lazily under `warm:` in `library.yaml` (the A2A plugin lists its SDK and `grpc`) and they are imported too when installed. `library_ioa.plugins.mcp` no longer imports its submodules in its `__init__` (import `MCPToolProvider`, `MCPClientFactory`, `MCPProviderSpec`, `McpLayer` from `.provider`, `.spec`, `.layer`); that cycle was the cause. A plugin with missing requirements is skipped and fails with its own message when used.
- The application manifest an experiment names is the manifest that runs: a misspelt `kind`, or a file with no `kind` next to a `mas.yaml` or `mas.yml` (and not an OASF record), is refused, naming the file and saying the sibling is not used, instead of silently running the sibling or running a typo as an agent. Only the exact names `mas.yaml`, `mas.yml` and `mas.json` make a file a MAS. `mas-lab validate` prints `runs: <path>` (or fails when the named file is refused) and the dry run prints the resolved manifest.
- A human approval no longer skips a deny. It only answers the hold it was asked for: the egress chain still runs (each plugin's HITL hold is read as ALLOW for the approved call, so another plugin's `BLOCK`, `RETRY`, `MODIFY` or `LOG` applies in either order), and the ingress chain still runs for a tool result. The ingress chain is first-match (`chain: stop`) for a new hold. With `hitl_once_per_turn: true` an approved class is not asked again in the turn, but later plugins still run, so a later `BLOCK` still applies (it used to run, for example `delete_all` after an approved `read_file`, or a secret tool result after an approved earlier result). Behaviour changes to know: an approved call is evaluated twice by each plugin (the hold, then the approved pass; `EgressIntentView.hitl_approved` tells the second).
- A turn ends clean however it ends. Every flow-scoped field of the kernel state (waits, held approval, pending call, machine states) returns to its default when the kernel goes idle, so an ingress `BLOCK_ON_ERROR` or `RETRY_ON_ERROR` no longer leaves the failed call's wait open and the next turn unanswered. An ingress retry now targets the failed call by correlation id.
- A pause cancels every engine wait and pending call but keeps the pending human answers (holds). The hold survives the pause: an answer that arrives while paused is remembered and applied once on resume, so an approval runs the held call exactly once and a denial is honoured; an abort still drops every hold. Holds are a collection keyed by request id (`QProduct.hitl_holds`): the results of a parallel batch that each need approval coexist and each resolves on its own, and a denial ends the turn with its sibling holds. Model and tool machines in an error state are reset to idle at the end of a step that leaves the kernel idle.
- A steer from idle starts a clean turn like a user input; a steer while a human answer is pending is refused with a recoverable `STEER_REFUSED` boundary error instead of overwriting the hold.
- No egress while paused or stopped: the kernel ignores every event but lifecycle ones, and the egress chokepoint refuses unless the lifecycle is running, for every design pattern.
- The chokepoint coordinator no longer writes the governance and observability fields of the product state; a test bans `q.<field> =` writes outside the kernel, machines and design patterns. See `docs/references/kernel-invariants.md`.
- More kernel fixes, each with a test that fails on the old code. A checkpoint carries every field of the product state and the run ledger's id allocator and sequence counter (it lost five fields and reused ids after a restore). A BLACKLIST verdict covers the named tool for the session (`QProduct.tool_blacklist`), not every tool. A hold in a parallel batch no longer drops the calls already judged (they run) or the calls after it (they are queued and judged one at a time). An egress `RETRY` asks the chain again under the same call id, bounded by `max_gov_retries`, instead of stalling the turn. The model call after a tool result is judged without that tool's name and arguments. A design pattern that raises, or any exception inside a step, leaves the state and the ledger as they were before the step. Only a model call registers as the session's interruptible task, so a tool of a parallel batch can no longer replace it or be cancelled by a steer. The deterministic patterns read only the tool results of the current turn (`supervised` failed on its second turn), and that mark is restored with the checkpoint.
- A conformance test holds every registered governance plugin and HITL responder to the kernel's obligations: a verdict of the contract's shape, the same verdict for the same input, nothing handed over is written to, and a deny is never turned into an ALLOW by a chain.
- Behaviour changes to know. A call a pause interrupts is answered in the ledger by an `ERROR` row (a tool is not stopped by a pause, so its outcome is unknown: "it may have executed"); its real result, if it arrives later, is dropped with a log line. An approved or retried call is judged under the id of its first pass, so a plugin that counts calls (`budget`) counts it once and a human is not asked twice. `HitlApprove` with no request id answers the one pending request and is refused (`HITL_APPROVE_AMBIGUOUS`) when several are pending. The driver no longer registers a call's wait itself; the kernel does when it authorizes the call, which closes a race with a pause.
- Checkpoint format. A checkpoint now carries every field of the product state, the hold collection (`hitl_holds`, with the answer stored while paused), `call_slots` and `pending_call_id`, and the ledger's id allocator and sequence counter; a restored kernel with fields it does not know is refused (`CheckpointVersionError`). Checkpoints written by the earlier versions are migrated: the one-slot hold becomes one hold under the same request id. Two cases are refused with a message because they cannot be loaded safely: a session-wide blacklist (`tool_blacklisted`), and a hold on a tool result that the old version did not save.
- For consumers of checkpoint and trace JSON. Ledger rows now carry `call_id` (the declared tool call a result answers, for a batch), and a tool result row carries the `tool_name` and `tool_arguments` of its call; a placeholder row (skip, deny, interrupted call) is added for each such call. The `governance` state in observability payloads can differ from before: the chokepoint coordinator no longer writes it into the product state, and a governance ERROR is kept after its turn.
- `service_stop` stops process services started by `service_start` (shared ServiceManager, process group, pidfile). Missing `service_stop` still stops at the end of the level; `keep_running: true` leaves the service running. `post:` services stop on error and Ctrl+C.
- `service_start` and `service_stop` module docs show the `pre:` / `post:` level hooks, not a nonexistent `pipeline:` key.
- A tool a system plugin offers from the live turn context is claimed and run: the engine's tool dispatch passes the turn context to every engine tool's `claims(tool_name, *, ctx=None)`, so skill tools execute. Their result is formatted as text like any other tool result (a dict result used to fail with a validation error).
- An agent whose tools come only from `spec.system_plugins` gets the tool loop.
- `mas-ctl chat` wires the subagent spawner and passes `--model` to the child agents it starts.
- `mas-lab benchmark pipeline run` stops with the library's error when a lab's library fails to load, instead of failing later on an unknown step.
- Removed the unused `mas.library.telemetry.codecs` span codecs; `library-lab` alone provides the `otel_traces` codecs.
- The default test run is offline: model calls go to a fake server, SLIM tests to an in-process node. Tests that need a network, Docker or keys live in `tests/functional` (`task test-functional`) and are not run by CI.
- A lab whose library fails to register is dropped whole (none of its libraries stay registered), so it no longer breaks every lab loaded after it, even when the working directory is inside it; a failed library manifest restores the registry and no longer keeps its package name claimed.
- `mas-lab benchmark pipeline run` resolves a lab's own `library.yaml` steps from any directory, like the controller.
- The cot, react and reflection moderator overlays set `params.max_steps`, and the reflection overlay selects the reflection pattern.
- Removed the `inject_lab_context` alias. `register_lab_dir` returns the position the root held before, and `restore_lab_dir` undoes one registration. Both are safe to call from several threads.
- Threads the runtime and its libraries start run in an empty context on every Python build (`mas.runtime.aio.new_thread`). Python 3.14's free-threaded build starts a thread with a copy of its creator's context variables, so a worker thread started from inside a call saw that call's frames, event stream and transport. A test fails on any direct `threading.Thread` in the sources, and nothing depends on the `thread_inherit_context` setting. The free-threaded CI job no longer leaves a runtime test out.
- Removed dead code found while moving the threads: the unimportable `mas.lab.components.controller.backends` module (it imported a module that does not exist and nothing imported it), `ObservabilityOperator.record_kernel_snapshot` and `ObservabilityOperator.audit` with its `AuditReport` model (no caller), the KG viewer's unused `get_composer_js` / `get_composer_css` and its `kg_composer` assets, the viewer's `offline` option (it still loaded Cytoscape from a CDN), its temporary file, and an unused reply helper in the local group link.
- `mas-lab plot kg`: the viewer page escapes the title and a `</script>` in a node label can no longer end the script element that holds the graph; the thread that opens the browser starts in an empty context.
- Native and OTel knowledge graphs of one run now agree (calls, states, transitions, edges, session and MAS-call intervals, `Run`). The native fold keeps an agent's `user_response` as its output instead of the context transcript, starts a resumed visit when its delegate returned, and closes a cut-off call at the last event (OTel did so at the replay's wall clock). OTel links every call to the calls that enclose it, names the run, and takes the session and MAS-call interval from the task span. `boundary_egress` is mapped on both paths. `compare_trajectories` checks it field by field.
- A run that raises or is cancelled closes the engine calls it left open.
- The qa-agent example traces and graphs and the Tutorial 1 sample trace are recaptured with the current event shapes. `observability-otel-json.yaml` loads again (the otel plugin declares `output_path` as a run path).
- A run cut off by its step budget no longer leaves the cut-off call's frame as the parent of later calls.
- The native graph keeps the reply text of an OpenAI-shaped response that also carries tool calls, and keeps a falsy tool result such as `[]`.
- The OTel completion pass names offered tools like the native path and no longer reads `True` as a number.
- An unfinished or errored processing span or MAS call read from OTel is not successful, as in the native graph; a processing span with no parent is dropped (logged) when the file holds several sessions.
- Golden fixtures and `capture_golden_run` keep repo-relative paths in `run_info.json`.
- The trajectory plot reads an agent's reply from `output` first.
- The observe-sdk profile exports ProcessingCall as `*.processing` by default.
- `run_normalize_otel` reads LLM request and return fields, the MAS call outcome, and ProcessingCalls from `mas.*` span attributes, and rebuilds the trajectory with the native path's function.
- Spans carry structured tool calls and processing content, declared in the span spec.
- A structured tool result is JSON text, not a Python repr. `State` and `Transition` have no invented name; the `MASCall` is named like `norm`; `Agent` and `MAS` are declared.
- Both paths share the session anchor edges.
- Native KG and OTel name `LLMCall` the same way, take Session and MAS identity from the events, and treat a failed, cut-off, or interrupted call as unsuccessful.
- The trip-planner moderator allows 40 dispatch steps, not 10.
- A lab's own `library.yaml` steps (a lab-local `snapshot_kg`, say) now resolve when the controller daemon runs the lab from another directory, including `/api/pipeline/run`. Library discovery adds the lab root to its search, not only the process cwd, and plugins of a lab loaded after the registry was built are added to it. When two labs in one process declare a library of the same name, the one loaded last wins. Two labs that ship the same plugin package name are refused. Before, the post pipeline failed with `Unknown step type`.
- `mas-lab init` never writes `OPENAI_API_BASE` for a custom URL (an infra called `openai` used to) and never a name that starts with a digit.
- The adversarial and trip-planner LLM judges follow `OPENAI_BASE_URL`, then `OPENAI_API_BASE`, like the engine.
- A tool whose `on_execute_tool` returns a coroutine through a `functools.wraps` decorator is awaited on the loop instead of raising under `engine.tool_worker: inline`.
- The sync tool path (`call_tool`) finishes an async tool on one shared helper loop, so a client kept between calls stays valid. It used a new loop per call.
- A `None` answer from `on_aexecute_tool` / an async `on_execute_tool` falls back to the legacy `execute` like the sync path does.
- `mas-lab init` gives a second infra name with the same slug its own variable (`MY_PROVIDER_API_BASE_2`).
- A LLM address taken from the shell (`OPENAI_BASE_URL`, `*_API_BASE`) logs one warning with its host: the explicit `api_key` is sent there.
- Closing an MCP session after the event loop is gone does not raise.
- The http call transport under `openai` and `mcp` keeps what the old clients had: the row's headers (an MCP bearer token reaches the server), redirects, a 120s LLM and a 30s/300s MCP timeout, the `verify_ssl` / `ca_bundle` TLS settings, and plain `http://` on an internal host. It holds one async client per event loop and closes them on stop. An OpenAI transport failure drops that transport's client.
- Closing an MCP provider stops its http transport. Engine stop closes the tool provider. An SSE or stdio MCP row gets no http transport.
- MCP `call_tool` refuses a name that is not advertised. An empty `tools` list is nobody.
- A tool-server row may list `http` and `mcp`; the provider already built them. A Flavour `bind.tools` stack that names them is a bind error.
- Binding a Flavour twice replaces its `bind.llm` / `bind.tools` stack instead of adding a second copy.
- A cache answer replayed through the provider layers must be a completion; a bare JSON answer is an error, not a message.
- `retry` for both llm and tool calls keeps the tool default (2 attempts, only for tools declared safe to repeat). `require_idempotent` blocks every failure class for a tool that is not idempotent. A bare `429` in a message is a rate limit; `4290` is not.
- `retry` and `circuit_breaker` refuse `per: all` on the shared engine call, where they never saw a failure. The async llm path reports the failure class like the sync path.
- A probe runs only for a tool declared idempotent, and off the event loop on the async path. A session refusal (`SessionPaused`, `ControlDenied`) is never retried. A spec conflict is retried up to 64 times, not 4.
- `activate_skill`, `list_skill_files` and `read_skill_file` can be called through the local provider: a system plugin claims a tool from the turn context. A failed system-plugin load binds nothing.
- A bad `subagents` setting (`max_depth`, `max_spawns`, `templates`) is a load error `mas-ctl validate` reports. `max_spawns: null` is unlimited.
- The v0.2 blog post links to `aaif.io`.
- An explicit pipeline retry keeps the params it named.
- Session close stops the llm and tool call layers.
- A withheld delegated turn includes the governance or boundary reason in the
  `[send]` failure text.
- An MCP client reuses one session for list and call after `connect`. The sync
  wrapper keeps that session on one event loop so initialize is not repeated,
  starts it once when parallel tool calls arrive together, reconnects after the
  server connection closes, and ends a stdio server at `close()` or process exit.
- Sessions on separate threads no longer disturb each other. Working memory is
  stored per session, so one session walking its entries cannot meet another
  session adding or dropping its own. The plugin registry and the shared LLM
  cache are created under a lock. Tests run eight sessions on threads, on one
  event loop, and on one loop per thread.
- A2A `message/send` gives each `contextId` its own runtime: kernel, context and
  engine, built again from the agent's manifest (`RuntimeInstance.conversation_factory`).
  Omit `contextId` and a new conversation starts. Conversations run in parallel
  and share nothing, and each one remembers its earlier messages: the turn is
  committed to its context, which the listener used to skip. A second message on
  the same id waits in a queue. At most 1024 conversations stay open; a further
  new `contextId` is refused with `TooManyConversations`. An agent that cannot be
  rebuilt (an injected engine) serves one conversation. A `run-mas` agent opens
  each conversation as a new copy of the whole MAS, wired like the run.
- `contract_call_*` has its own `call_id`. The inner `llm_call_*` / `tool_call_*`
  keeps its `call_id` and parent. A span store keyed only by `call_id` no longer
  overwrites the model tokens with the wrapper.
- When no LLMProxy `api_base` is set, `OPENAI_BASE_URL` (or `OPENAI_API_BASE`) is
  used. The missing-address error names the infra manifest and that env var. The address reaches the LLM
  provider too, not only the engine's own label.
- A denied tool is that call's result. The next model call is a later step, not
  started from inside the denial. In a parallel batch the allowed siblings still
  run, and the model sees every denial.
- A batch with more calls than `engine.queue_depth` runs in chunks of that size, in
  order. It no longer fails with "engine outbound queue full".
- Plugin tools on the async path overlap in a parallel batch. `on_aexecute_tool`
  or provider `acall_tool` runs on the event loop. A sync tool runs in a thread by
  default; `engine.tool_worker` (`thread` or `inline`) and `engine.tool_concurrency`
  in the RuntimeEngine manifest set where and how many. A plugin tool gets the same
  frozen `ToolCallContext` wherever it runs, so placement changes timing only. A tool
  that must change session state (skills) declares `kernel_state` and runs inline.
  Each sync tool class is logged once (a warning under `inline`, which blocks the
  event loop); the authoring guide explains how to write the async version.
- A parallel batch commits as a unit. Every call is decided first; a HITL pause,
  TERMINATE or plugin error stops the batch with no call left waiting and no
  envelope left open. Checked over every combination of decisions for 2 and 3 calls.
- With `parallel: false` every call of a reply runs, one at a time in order, and
  the model is asked once after the last result. Before, only the first ran and
  the model had to ask again for the rest. A denial is that call's result; a HITL
  pause keeps the rest queued.
- A governance plugin name that is not registered as a governance plugin is now an error. It was a logged warning
  and the plugin was skipped, so a typo in a Control disabled it silently. The runtime names no fallback plugin.
- The Agent deprecation warning printed a literal `{whom}`.
- `governance-off` is an Overlay that targets Control: empty governance and native events, so stacking it after a governance Control clears those policies.
- Applying the same Control twice does not attach the same plugins twice even when two selectors match.
- `--events-sink` and Flavour `bind.events` add a sink and keep native `events.jsonl` unless a Control named the observability list (including `[]`) or leftover agent observability named plugins.
- An MCP tool that declares a `ctx` parameter gets the SDK context on Python 3.14: the registered wrapper keeps its
  annotations, which `functools.wraps` no longer copies there.
- Native `llm_call_end` reads top-level `tokens_used`, `model`, and
  `finish_reason` (the shape the runtime actually writes). Native
  `AgentCall.success` follows an `ok` / `success` execution status.
- `library-lab` defined `DeterministicVerifierPlugin` twice in one file;
  only the first class ran.
- Native CallAnnotation kinds (`state_update_*`, `context_assembled`,
  `observability_*_execute_*`, `client_response`, …) sit in an
  `annotation` layer, off by default, matching observe-sdk. Parallel
  group events emit a `ParallelGroup` span when a run actually forks,
  not a CallAnnotation. `compare_kg` can restrict the check to a list
  of `node_types`.
- A design pattern's protocol lines are built for each LLM call from the
  pattern's current phase. `plan_execute` synthesis and replan calls and the
  `tree_of_thoughts` final call now see their own instructions instead of
  the first phase's. The lines no longer pile up in the system prompt, one
  copy per turn.
- Memory seeds appear once in the system prompt. They were added twice on
  the first turn and once more on every later turn.
- ctl rejects a bad checkpoint on save and load. Disk or hybrid
  storage with no directory is a ValueError.
- A leaf scheduler reads the in-flight model from the call wrapper, so
  two models on one connection get separate pacing buckets.
- A middleware step with no `for` wraps llm calls only, same as before
  this branch. An empty `for` list is llm, not every kind.
- `mas-ctl infra resolved` prints `api_base` / tool `url` without userinfo or
  query.
- Destination tool steps wrap the server that claims the tool name,
  with the same explicit-over-star rules as tool routing. A star
  destination does not wrap runtime system tools. Once advertised
  names are known, it wraps only those names.
- The env override (`MAS_CTL_MODEL` / `MAS_LLM_MODEL`) also sets the
  eval judge when `models.judge` is omitted, so scoring uses the same
  model as the agents. `models.judge` and `evaluation.model` still win.
- A `per_run` step under experiment-level `post:` fails at parse,
  including `--dry-run`.

### Added

- Move retry, the circuit breaker, cache, scheduler, fault inject, delay,
  drop, fail, corrupt, and replay off separate plugin types and onto
  steps around llm, tool, and send calls.
  `standard:llm-proxy-hardened` and `standard:tool-server-hardened`
  list retry outside the breaker (`failure_threshold` 5, `reset_timeout_s` 30,
  `on: [unavailable]`). `standard:retry-llm`, `standard:retry-tool`, and
  `standard:circuit-breaker` are the same steps as standalone refs. The breaker
  keeps its state in the running spec (`spec.layer_state`); after
  `reset_timeout_s` exactly one call is let through as the probe. A tool that
  declares a `probe` leaves the running spec when its circuit opens and
  returns when that probe succeeds.
- Stop retrying inside the engine; when a run omits retry, insert one
  (LLM 4 times, tool twice when the tool says it is safe to retry),
  marked `(default)`. `mas-ctl infra list`, `show`, and `resolved` print
  those steps and mark the default.
- `with-hardened` was an overlay that patched the agent spec; it is now a
  Control for call ceilings and error policy. The circuit breaker moves
  to `standard:llm-proxy-hardened` and `standard:tool-server-hardened`.
- Give each of those steps a name (`retry-llm`, `breaker-llm`, ...) and an
  off switch. A name the runtime does not know is an error at start.
- Agent `spec.system_plugins` grants runtime syscalls (`inform_user`,
  `request_human_input`, `send`, `pause_session`, `subagents`, `activate_skill`,
  `run_skill_script`). A plugin owns session state and may expose several tools.
  `subagents` advertises `create_subagent`, owns the spawn ledger and runs the call (the
  session executor binds the spawner that builds the child; sync and async); a session
  checkpoint or in-memory snapshot restores system plugin state, and a restore keeps the
  ceilings the spec sets and the spend the snapshot saved. `send` is the engine's delegation
  and claims only the `delegate_to_<id>` names the model was offered. An empty list loads none, except
  skill plugins implied by `spec.skills`. Unknown names, `enabled: false` of an
  unknown name, and two plugins exposing one tool name in one agent are load
  errors. Overlay `$op.add` / `$op.remove` patches `system_plugins` by plugin id
  and `mas-ctl validate` errors on an unknown name there too.
- Flavour `spec.control` attaches `kind: Control` documents (observability and
  governance sets) to agents by `$all`, `$entry`, `$not-entry`, `$delegates`, one
  id, a list of ids, or the same agent path as `--override` (`.mas.agent[id]` /
  `.mas.agent[*]`). Each id is looked up in the registry. Matching Controls union
  by plugin id. Governance plugins on the same transition run in `priority` order
  (higher first, default 0). A plugin's settings are a map. Attach does not copy
  lists onto the agent. A Control names plugins and uses paths relative to itself:
  an absolute path in a Control, a path that walks up with `..`, or an absolute
  `ref` in a Flavour's `spec.control`, is refused. A Flavour `ref` cannot walk
  out of that Flavour's directory with `..`. A plugin resolves its relative paths
  against the Control's own directory. A stacked lab Control overlay copies those
  lists onto the agent dicts the bench kernel reads, and warns once when an empty
  list replaces leftover YAML. `$entry` is `workflow.entry` or `spec.entry_agent`;
  omitted, it matches nobody. `$delegates` is that entry node's `delegates_to`
  list; omitted or empty, it matches nobody. `mas-ctl compile` does not copy
  Control lists onto the resolved spec. A Flavour with no Control, and a Control
  that names no plugin, add none. A Control file is plugin lists only. Retry and
  circuit_breaker stay on Agent `spec.control` (deprecated, still applied). They
  are not Control plugins. `spec.control`, `spec.plugins`, and `spec.impair` on a
  Control are refused. A relative path in a plugin setting must be listed in
  `path_params` (a file next to the Control) or `run_path_params` (a path the run
  writes); an unlisted one is refused.
- `--control REF[@SELECTOR]` (`chat`, `tui`, `serve`, `run-mas`, `compile`, `infra resolved`, `mas-lab benchmark`) attaches a
  Control to the session's Flavour from the command line; the run hash includes it. `--events-sink ROW` adds a row to `bind.events`.
  `serve` takes `--no-events` and `--events-format` the way `chat` does.
  A scenario's `overlays.control` attaches Control files the same way. The flags are another way to write
  the Flavour, not another mechanism. Shipped Controls live in `controls/`
  directories
  (`pkg://mas.library.standard/controls/…`, `library-samples/controls/`, the tutorials).
  Shipped constraint overlays (`observability-native`, `with-hardened` governance,
  tutorial HITL) are Control documents.
- Bundled flavour `prod` sets `require_usage`.
- Flavour `bind.events` (and `--events-sink ROW`) names infra Application rows to send events to. Each
  row adds the plugin its `protocol` names and gives it the row's settings.   Native `events.jsonl` still
  records unless a Control named the observability list (including `[]`) or leftover
  agent observability named plugins. `--no-events` and an explicit
  `--events-format` still replace the set.
- Flavour `spec.require_usage`: every agent of the session must have a
  bind chain or an agent-keyed Application row.
- PyPI names are `mas-lab-runtime`, `mas-lab-ctl`, `mas-lab-library-*`,
  and `mas-lab-component-*`. `mas-lab` is an empty meta-package that
  installs the rest. The `mas-lab`, `mas-ctl`, and `mas-runtime`
  console scripts are unchanged. Wheel names are read from each
  `pyproject.toml`; code, install hints, and human docs use directories
  and `mas._dist` instead of copying those strings. Schema registry
  `source` is a directory key (`runtime`, `bench`, `core`, `controller`).
- library-ioa adds a SLIM layer.
- Communication is a stack of layers.
- A2A framing runs over SLIM through that stack.
- Flavour bind names the infra rows of each agent's chain; usage defaults
  to connect.
- [Tutorial 7](docs/tutorials/07-slim-link/README.md) moves a desk onto a
  SLIM node with a Flavour, splits it across two processes, and mixes in
  an A2A server.
- `design_pattern: state_machine`: the entry agent's behaviour as a table of
  named states. Each state delegates to agents, runs any registered design
  pattern as its child (ReAct, plan-execute, another state machine...), runs
  regions in parallel, calls a tool, or ends the turn; guarded transitions pick
  the next state, and `signals` (a step budget, a timeout, an outcome, a steer) can
  move the machine from any state. Replies are read as JSON fields (checked
  with a pydantic model) or a leading word. The agent is told the format from
  the same spec, an unreadable reply is asked again with the reason, then the
  state fails closed, and a public transcript can be kept per state.
- `design_pattern: moderated_rounds`: a preset of `state_machine` for a group
  that must agree on one plan. Fixed-order rounds, a decider's JSON action
  after each, and a confirmation round per proposed plan.
- `mas-ctl infra list` prints installed refs (`--type` filters kind).
  `mas-ctl infra show REF` prints that catalog entry (connection and pipeline,
  with params). A middleware ref prints its listed steps. A RuntimeEngine ref
  prints the kernel fields it applies (`queue_depth`, `stream`), not a call
  pipeline.
  Destinations that are not on the ref or the merged run are omitted.
  `mas-ctl infra resolved` prints the steps a session actually runs around
  llm and tool calls (same as chat and run-mas). Each LLM and tool chain
  (`for` / `per` / `max_attempts` on every step) and each agent's comm stack.
  A default retry is listed and marked `(default)` when the run does not
  list one.
  `--connections` / `--pipeline` print one view.
  `--json` is a stable document. `--infra-ref`, `--runtime-ref`, `--override`,
  and `--middleware` on `resolved` match chat and run-mas.
- Several `LLMProxy` refs stay separate leaves. The model name (and
  `models.mappings` aliases) selects which leaf provides the call —
  same shape as tool-name routing. Eval uses `experiment.models.judge`.
  Middleware plugins declare `per` (`all` or `destination`): `llm_cache` is
  one step on the live engine; scheduler and fault injection run on each leaf
  (`PipedLLMProvider` is that leaf call). `for: tool` `per: all` wraps the
  engine's tool call; destination tool steps wrap the tool server that
  claims the name (`PipedToolCall`). Callers keep `LiveLlmEngine`. Each
  leaf uses its own `api_key`.
  Cache lookup tries the routed key, then the pre-routing preview hash when
  a single leaf is configured; several leaves never reuse an old-key hit.
  Writes use the routed key only. See
  [Several LLMProxy refs](docs/manifests/infra.md#several-llmproxy-refs).
- `AgentCommContract.send` / `asend` take optional `headers`. Implementers
  must accept the argument. Only `traceparent`, `tracestate`, and `baggage`
  copy onto a later send; other keys stay on this send. A bad trace id
  starts a new trace. A too-long `tracestate` or `baggage` value is dropped
  so the send still goes through. `TraceContextLayer` writes a correlation
  id (not an OpenTelemetry span). A2A accepts `headers` and does not put
  them on HTTP. See [Communication headers](docs/references/comm-headers.md).
- You can stack `agent_comm` plugins: a link at the bottom, decorator
  layers above it. A stack of one is that layer. Starting the stack
  starts every layer once, bottom first. Plugins declare capability
  flags; a plugin that declares nothing is unknown and cannot claim
  isolation, end-to-end encryption, reliable delivery, or persistent
  groups. The stack turns flags on, never off. `SendContext` is
  immutable. The caller may set headers and intent; the link sets
  sender from its `agent_id`. See
  [Communication stack](docs/references/comm-stack.md).
- In-process group link: send reaches one peer, any instance of a
  service, or a room. The shared group is passed in from Python; session
  and config do not share one yet, so two links given only a name cannot
  talk. send keeps the three call ids; async send uses the async handler
  when it exists. stop removes the agent, deletes rooms it created, and
  refuses later sends. A callback takes the message; otherwise receive
  and drain empty the queue. A send with no handler raises. Creating a
  room someone else already made raises. If one queue is full, nobody
  gets the message. See
  [Communication stack](docs/references/comm-stack.md).
- Send tool: the model still sees only `delegate_to_<id>`, with the same
  `task` and `context_id` arguments. A Python `send` call uses the same
  path. The target of `delegate_to_b` comes from the tool name; extra
  `target` or `intent` arguments are rejected. With no peer list, nobody
  is reached. Unknown intent is an error. A user tool named `send` is
  left to that tool. Intent is `SendContext.intent`. `send` passes
  `headers=` and `context=` only when the plugin's `send` takes them.
  A session's `agent_comm` and `agent_comm_routes` replace the ones
  given at construction; routes replace whole. Wiring the entry engine
  passes `allowed_peers=` to the registered delegation plugin. Traces
  and the knowledge graph treat a handoff as `concept=agent_comm` or a
  `delegate_to_` name, not a user tool named `send` or a tool with a
  `target` argument. See
  [Communication stack](docs/references/comm-stack.md).
- Send intents: `inform` and `ask` still run a turn and the caller
  waits. `inform` then returns `delivered` and drops the reply; a peer
  error still raises. The in-process links label the text as an
  untrusted peer message. That label is a hint to the model only;
  sender and intent also sit on the `inbound_send()` seam and on
  local-group handler kwargs. A channel message is intent `publish`.
  An empty intent stays empty. A link that does not honour `inform`
  or `ask` (A2A is one) refuses them. `task` and `delegate_to_*` stay
  the same. See
  [Communication stack](docs/references/comm-stack.md).
- Send steer: `send(..., intent="steer")` calls `ControlContract.scoped`
  then `steer` on the session the link maps for that target, not the
  send `context_id`. The scoped handle is the intersection of the
  passed control and a peer token (actor is the sender, surface
  `peer`, only that session); it cannot gain a steer right the parent
  lacked. `steer()` does not take `sender` or `source`; those come
  from the capability. Mode defaults to `after` at the tail so a peer
  does not jump a human's pending input. Peer entries queue at the
  tail in every branch. `after` on a paused session waits in the queue;
  `preempt` and `replace` are refused. The kernel turns
  `OperatorSteerReceived` into context assembly for every pattern.
  `ControlContract.steer_modes` lists what the pattern accepts.
  Deterministic patterns accept `after` only; `preempt` and `replace`
  raise `ValueError`. If the pattern plugin cannot be read, only
  `after` is allowed. Idle `preempt` and `replace` from a peer queue
  at the tail. Who may be steered is a list; empty means nobody. The
  steer text is labelled as an untrusted peer message; sender and
  intent ride the symbol. A send through the send tool also needs the
  target on `allowed_peers`. A2A still refuses `steer`. See
  [Communication stack](docs/references/comm-stack.md).
- `mas-lab telemetry errors`, `conversation` and `calls` read a converted span
  file: count spans by status, print the conversation in order, and list the
  calls to named tools with their inputs.
- `mas-ctl chat --cache-read-only` (and `mas-ctl serve --cache-read-only`) replays recorded answers only: no LLM call, no cache write,
  no API key, and an immediate error on an unrecorded prompt. Without it, a live run still
  requires the key up front.
- `mas_ctl.cache: read-only` in `config.yaml` makes `--cache-read-only` the default for `mas-ctl chat`
  and `serve` in that workspace (an explicit `--cache-write` or `--no-cache-read` wins).
- `mas-ctl serve --listen NAME=a2a://host:port` serves an agent without an infra file, the
  mirror of `--connect` (`usage: deploy` instead of `usage: use`).
- Scope-based controller API (`/api/scopes`, `/api/kinds`,
  `/api/scopes/{scope_id}/items`, `/api/choices`, `/api/runs`,
  `/api/artifacts`, `/api/uploads`, `/api/info`)
  so the UI never sees a server path. Labs and libraries are distinct scopes;
  applications are versioned (`name@vN`).
- `mas-lab serve --cors-origin`, `--token-file`, `--state-dir`, `--workspace`, `--host`.
  `--workspace` (and `MAS_WORKSPACE_ROOT`) is the project folder for
  `config.yaml` and the writable Workspace library (`<workspace>/library`).
  An explicit `mas_lab.labs_search_paths` (including `[]`) is the exclusive
  catalog; without it, installed packages and cwd-walk stay in the list.
  Benchmark trees under `paths.labs_dir` appear on the matching experiment
  page.
- UI connection screen, Vitest/MSW/Playwright, and `yarn verify:api`.
- Default UI scope from `window.__MAS_LAB_DEFAULT_SCOPE__` (alias
  `__MAS_LAB_DEFAULT_LIBRARY__`), else the first scope that has items.
- Labs catalog at `/` and `/labs` lists every lab the controller discovered.
  `POST /api/scopes` creates a lab (optional local library) on the first
  `mas_lab.labs_search_paths` entry. New experiments are created inside the
  selected lab.
- Session conversation archive: every turn is a leaf; summaries point at
  children (nested ok). Assembly projects the covering set into chat
  `messages[]` — the model never sees chunk ids. Each call records
  `archive_view_id` on telemetry (`context.assembled`, processing-call
  spans). Inspect with `inspect_archive(session_id)`. Persist only when
  `mas_ctl.archive.enabled` is true (default false); a path or events file
  does not turn it on. Off disk forces deep checkpoints.
  `spec.checkpoint.portability` is `self_contained`/`deep` or
  `reference`/`shallow`. Reviewed history knobs:
  `pkg://mas.library.standard/overlays/production-memory.yaml`.
- Output-token limits are configurable through model and infra manifests.
  `on_truncation` supports `ignore`, `warn`, `error`, and bounded `escalate`;
  `--max-tokens N` aliases the agent models `--override` path. Requests omit
  both output-token fields by default, never send both together, and fit a
  configured budget to `context_window`. See
  [Output-token limits](docs/manifests/agent.md#output-token-limits).
- `mas-lab benchmark publish-hf` uploads an export archive to a Hugging Face
  dataset repo, and `import-hf` downloads and restores it. Publishing is
  private and review-based by default (`--visibility`, `--create-pr`) and
  prints the commit SHA. `import-hf` takes `--revision` to pin a commit and
  `--sha256` to verify the tarball before extraction; without `--sha256`
  nothing is verified. See [Sharing benchmarks](lab/docs/sharing-benchmarks.md).

### Changed

- Stop retrying inside the engine. Retry is a step around the call. When a
  run omits one, insert it (LLM 4 times, tool twice when the tool says it
  is safe to retry; `retry_on: [transient, unavailable]`).
- Syscalls are granted in `spec.system_plugins`, not `spec.tools`. A plugin loads
  when named, when its library row is `default_enabled`, or when its own rule over
  the spec grants it; `enabled: false` turns off all three.
- `--events*` is a shortcut on the run. `--no-events` and
  `--events-format` `native` / `otel` / `both` replace the plugin set.
  `--events` only forces recording; `--events-file` and `--events-stdout`
  name native's file and stream, so they add `native` when it is not
  selected. `bind.events` adds a sink and keeps native when no Control named
  the observability list (including `[]`) and no leftover agent named plugins.
  Precedence: those flags, a Control's
  `observability`, the agent's, Flavour `bind.events` rows, then native.
- `--no-control-dir` skips the live control endpoint (`mas-ctl control attach`).
  It is the pair of `--control-dir`, not of `--control`. `--no-control` is the same flag.
- Bench records native events without replacing the agent's plugins.
- The run hash includes Control bodies and `agents` selectors, resolved
  when the Flavour loads. Control observability sinks and leftover Flavour
  `observability` stay out; the `native` `categories` filter is in.
  Cache keys that include Control, or that used leftover bundled `local`
  / `local-benchmark` keys, change.
- Bind is one path for every entry point; it refuses secrets and ids a
  layer cannot name.
- A SLIM link reconnects after five read failures.
- A local-group send waits at most `reply_timeout_s`.
- A2A REST uses `application/a2a+json`; an unsupported type is 400.
- `mas-ctl infra resolved` prints each agent's comm column from its Flavour
  chain, the `protocol` of the row that reaches it, or the library default
  `agent_comm` plugin.
- Application rows: the schema requires `protocol` but no longer `url`,
  because an endpoint row with no address (A2A framing above a transport,
  an in-process channel) is valid; ctl still requires `url` on an
  agent-keyed row.
- `agent_comm/stack` runs on the generic `Stack`: every send carries a
  child W3C `traceparent`, and a layer error is an `AgentCommError`
  (`StackSendError`).
- The lab run hash leaves a Flavour's `bind` out.
- The interactive prompt (`You: `) is written only to a terminal, so piped
  input no longer prints `You: You: ...`. A request another agent sends to
  the entry agent is shown under the agent's label, not as the user's.
- Lint tasks and CI run `ruff format --check` next to `ruff check` on the
  Python a branch changes.
- load_yaml_file reuses a parse when the content hash matches; a
  same-size rewrite with a frozen mtime still reloads. ctl inlines
  overlay schema fragments once. validate_data on a sample mas.yaml
  went from 0.18 s to 0.006 s.
- A usable tool server whose protocol has no provider is an error. It
  used to bind the implicit local provider. A deploy-only server is
  not a client. The last explicit local tool server wins.
- A `delegate_to_` name with a blank target is not a handoff. The helper
  strips whitespace and returns nothing.
- `mas-lab benchmark publish-hf` and `import-hf` take `--token` or
  `--token-file`. If neither is set, ctl reads secret `hf` from the store
  (`HF_TOKEN` is not read). `import-hf --dry-run` uses a token when one
  resolves and does not require one when none does.
- `mas-lab benchmark export` builds `source/` from an allowlist of folders
  and file types, skips `.env*`, keys, and certificates, fails if a sensitive
  file is found, and writes archive-relative paths only to `MANIFEST.json`.
  `import` skips members and links that resolve outside the extraction root
  and aborts on an unsafe `MANIFEST.json` path.

- Public GitHub and docs URLs moved from `outshift-open/mas-lab` to
  `ioc-project/mas-lab` (`https://github.com/ioc-project/mas-lab`,
  `https://ioc-project.github.io/mas-lab/`). On an existing clone:
  `git remote set-url origin git@github.com:ioc-project/mas-lab.git`.
- Docs name the ontology SCOPE
  (`https://ioc-project.github.io/scope/`). The ontology package is
  `ioc-scope-ontology` (`scope_ontology`); `norm` still comes from git.
- Schema `$id` values are vocabulary ids (`mas/v1#…`, `mas-lab/…`), not
  hosting URLs.
- Docs: [Open standards](docs/standards/index.md) covers OpenAI Chat
  Completions, MCP, A2A, Agent Skills, and OpenTelemetry (AGNTCY
  `ioa-observe-sdk`). ADRs are ordinary pages (terminology in
  [repo structure](docs/what-is/repo.md), the event stream in
  [event model](docs/references/event-model.md), UI identity in
  [Controller API](docs/cli/serve.md)).

- UI routes are `/libraries/:scope/…` and `/labs/:scope/…`. Create/edit flows
  use `POST/PUT /api/scopes/{id}/items`. Picker lists come from `/api/choices`.
  Opening the UI without a scope stays on the labs catalog instead of jumping
  into the first library. Create/copy from a lab prefers that lab and its
  local library; other writable libraries stay available.
- Canvas layout binds through Overlay `spec.target` and an empty `spec.patch`.
  The lab registry indexes layout overlays by that target and GET attaches
  them when both the app and the overlay exist, in any order.
  Canvas `x-*` keys live only on that layout overlay, never on spec overlays.
  Sample MAS snapshots keep canvas coordinates on those overlays.

### Deprecated

- `mas-ctl infra show` as a merged run: use `infra resolved`. `infra show REF` is
  the catalog entry. The old invocation still works and warns.
- Deprecate agent `spec.control.retry` and `.circuit_breaker`: they still
  apply, warn once, and become steps around the call. Prefer a `retry` /
  `circuit_breaker` step.
- Deprecate plugin types `infra_middleware` and
  `circuit_breaker`, and the pipeline key `middleware:`: each still loads,
  warns once, and names `layer`.
- `{kind: system, name, params}` in `spec.tools`: list the plugin in `spec.system_plugins`.
  It grants the same plugin (`params` become its settings, `enabled: false` turns it off) and
  warns once; `mas-ctl validate` warns per entry. When both name one plugin, `spec.system_plugins`
  wins. The Agent schema marks the entry deprecated.
- The `spawn_subagent` plugin name (use `subagents`; its tool is `create_subagent`), the
  `system_tools=` argument of the host tool-provider loaders (use `system_plugins=`), and the
  `system_tool` plugin type (use `system_plugin`). Each still loads and warns once.
  Overlay `$op.remove` of `spawn_subagent` removes `subagents`. `mas-ctl validate` on an Overlay
  errors on an unknown plugin name in `$op.add` / `$op.remove`. A leftover `system_tool` row
  still receives its named settings and still wraps `hitl` / `user_io`.
- Passing a Control with `-o`, and listing Controls under an Overlay's `spec.control`, still work and warn
  once per run: attach Controls with `--control` or a Flavour. A scenario's `overlays.control` attaches
  Control files the same way `--control` does.
- The `trace_context` agent_comm layer: every stack now stamps the
  `traceparent`. It still works.
- `BoundLayer` decorators: write a `Layer` instead. A `BoundLayer` still
  works in `agent_comm/stack`: `adapt_legacy` makes it a `Layer`, as it does
  for an `agent_comm` link.
- `workflow.nodes[].delegates_to` is deprecated, still supported, no removal
  date. `mas-ctl validate`, `compose`, and `run-mas` print the warning once
  per compose. A second compose prints it again. `--no-validate` is silent.
  Empty lists do not warn. Overlay patches that set a non-empty list warn
  too.
- `workflow.nodes[].dispatch` (`parallel`, `all`) is deprecated, still
  accepted, and ignored: it never fanned out to a node's peers. Fan-out is
  the model's own choice of parallel tool calls. Validation and compose warn
  once, listing the nodes that set it. The two samples that set it no longer
  do.
- Infra `usage` on Application endpoints and ToolServerRegistry servers is
  now `connect`, `listen`, or `[connect, listen]`, the same words as the
  `--connect` and `--listen` flags. `use`, `deploy`, and `use-and-deploy` are
  deprecated aliases: still read, no removal date. `mas-ctl validate` warns
  per row and compose prints the warning on stderr. `--connect` and
  `--listen` now write the new values.
- Agent and MAS `spec.observability`, `spec.governance` and `spec.control` are
  deprecated and still applied: they constrain a run rather than define the agent, so
  they belong in a `kind: Control` a Flavour attaches. `mas-ctl validate` warns once per
  file. The shipped Tutorial 13 and governance examples moved to Control.
- Flavour leftover keys `agent_comm`, `tools`, `telemetry` and `observability`, and a
  leftover `control` mapping, are deprecated and ignored: the schema still accepts them
  and nothing reads them. Validation warns once, listing the keys that are set, for a
  Flavour file passed with `--flavour PATH` (`mas-ctl` and `mas-lab`), and in
  `mas-ctl validate` for a Flavour file or overlay; the bundled flavours stay
  quiet. `--no-validate` is silent.
- `mas-ctl flavour list` is deprecated: it still lists the bundled files and prints a
  warning on stderr. Pass `--flavour PATH` to a Flavour file, or a bundled name
  (`local`). The unknown-flavour error names those two routes.
- `--bind NAME=URI` is a hidden alias of `--connect`. It still works and prints
  a warning. It remains for one release.
- `/api/libraries/**`, `/api/jobs/**`, and `/api/experiments/**` (results tree).
  They remain for one release as adapters. `__MAS_LAB_DEFAULT_LIBRARY__` is an
  alias of `__MAS_LAB_DEFAULT_SCOPE__`.

### Removed

- `MAS_UI_PLOTS`, `MAS_UI_FOLDS` and the `mas.lab.ui.folds` entry point. A live plot is a function of the records of its stream, the same live and from a file; there is no separate fold.
- Drop LLMProxy `spec.proxy.retry`. Retry is a step around the call. The
  schema accepted the field; the resolver never applied it.
- Drop `request_with_retries` and `arequest_with_retries` in
  `mas.library.standard.plugins.llm.http`, and the `plugins.reliability`
  package with `ThresholdCircuitBreaker`. A provider calls `request_once`;
  retry and the breaker are steps around the call.
- `node_dispatch` and `uses_parallel_dispatch` in
  `mas.runtime.boundary.delegation.policy`, and ctl's
  `fanout_workflow_delegates`: they read `workflow.nodes[].dispatch` and
  nothing outside their own tests called them. `dispatch` is deprecated and
  ignored.
- The `_make_runtime_handler` alias in `mas.ctl.cli.commands.serve`; use
  `mas.ctl.session.exposure.make_runtime_handler`.

### Breaking

- The runtime is async end to end. A driver, engine, call layer, LLM provider, context assembler, summarizer, tool dispatch, send, delegation, spawn, inbound serve chain and turn all await. The sync twins are removed: `ainvoke` replaces `invoke`, `achat_completion` replaces `chat_completion`, `aexchange_preview` and `aexchange_snapshot` replace their sync forms, `asend` replaces `AgentCommContract.send` and `Layer.send`, `adelegate`, `acall_delegate_tool`, `aspawn`, `acall` replace their sync forms, `aexecute_engine_tool` replaces `execute_engine_tool`, `atick` and `aprobe_tool` replace `tick` and `probe_tool`, and the registry and manifest provider keep only `acall_tool`. The session turn (`RunTurnFn`) and the inbound `Handler` are coroutine functions; `SessionTurn` is gone.
- A plugin may still be sync or async. A hook that returns an awaitable is awaited, and a plain `def` callback (a tool, an `on_request`, a `run_turn`) runs without blocking the loop where the plugin says so. An LLM provider must provide `achat_completion`.
- A caller that is not async uses `SessionController.run_turn`, `feed` or `submit_hitl`; each runs the one async implementation on its own private loop and refuses to run inside a running loop. The helper loop thread of the sync tool path is gone.
- The A2A client is async (`asend_message`, `aget_agent_card`; no `close`), and the HTTP layer opens an async client per send. A turn guard (`ChainHandles.turn_lock`) is a `TurnGuard` taken with `async with guard.ahold()`; it is re-entrant along one call chain.
- `check_layer`, `check_transport` and `check_agent_comm` are coroutines; `check_agent_comm_async` is removed.
- LLM calls no longer send `max_tokens: 2000` implicitly. Without a model,
  infra, or environment value, the server default applies. Set
  `spec.models[].max_tokens` to keep the previous cap. Provider-level cache
  entries recorded with the implicit 2000 no longer match.

### Changed

- `--connect NAME=URI` is the shortcut for a remote peer or tool. A bad
  `NAME=URI` value is a usage error (exit 2), not an uncaught exception.
- `working_memory_messages` is accepted and ignored. Live tool rows are kept
  until the token trimmer (model window minus completion reserve) needs space.
  The old default of 20 rows could drop an `activate_skill` body mid-protocol.
  Tools attach generic `chunk` metadata (`pin_policy`, `semantic`,
  `section_id`); the archive never sniffs `<skill_content>`. Runs that never
  hit the window assemble the same `messages[]` as before.

### Fixed

- After a dropped LLM connection, the next try opens a new HTTP client
  instead of reusing the dead keep-alive pool.
- A streamed LLM response is not retried once a chunk has already been shown.
- A2A still closes a finished task when the installed SDK takes the task
  object instead of the id.
- A non-ASCII API key (for example a pasted `…` placeholder) is rejected up front with a clear message
  instead of failing inside the HTTP client.
- Tutorial 1 no longer repeats the tools' descriptions in a `tool_usage` prompt (they are
  sent to the model with every request), and the sample `calc` tool describes itself
  generically instead of as a travel-fare helper.

- Activated skill content is no longer summarized or dropped by history
  compaction (agentskills.io Step 5). `summarising`, `sliding_window`, and
  `stack` keep each `pin_policy: never` instruction as its own `system`
  row; the summarizer sees a stub instead of the body, and the assembly
  trimmer never removes the row. This holds with `pin_activated: false`,
  which used to lose the body after the first compaction. With the default
  pin, the history copy is dropped from the request so the body is sent
  once. See
  [Skill content is never compacted](docs/manifests/summarization.md#skill-content-is-never-compacted).
- Overlay patches that target one agent of a MAS (`patch.agents.<id>`,
  `$entry`, `$not-entry`, `$all`, `$delegates`) are merged onto the loaded
  Agent YAML. An agency row stays `{id, ref}`. The MAS document is
  not a parking lot for Agent fields (no in-memory `_agent_patches` map,
  no leftover skills/tools/context on the row). Resolving `$op.add`
  against an empty row used to replace the agent's own skills; that drop
  is gone. A base MAS still cannot declare skills (or tools, context, …)
  on an agency row. `spec.models` remains the MAS-level agent-inherited
  attribute.
- `model: any` (or an omitted pin) no longer falls through to package
  `defaults.yaml` (`gpt-4o-mini`). Engine construction raises if nothing
  explicit remains: `spec.models`, MAS default, `experiment.models.main`,
  workspace `config.yaml` `defaults.model`, `--model`, or `MAS_CTL_MODEL`.
  A `scripted_response` agent does not need a pin; it uses SimulatedEngine.
- `agentbridge-task` stack layer (`library-ioa`): the task header of the AGNTCY agentbridge (`task_id:`, `pattern:`, `epoch:`, then `body:`), written on send and read on receive, above the identity layer (priority 20, identity 10) so it is inside the seal. On send the three fields come from the send's `x.agentbridge.task_id`, `x.agentbridge.pattern` and `x.agentbridge.epoch` fields, else the row params `pattern` and `epoch`, else the context id; a send with no task id or no pattern is refused. On receive the text is cut at the first `body:` line as the agentbridge listener does (pattern and epoch read from the end, so a task id may hold line breaks), after dropping the `POLIS-VP/1` credential layer (a bad one fails the message; the token is not verified); the agent gets the body and the fields are in the message fields under the same names. Any other text passes unchanged and a forged field of those names is dropped. Checked in both directions against the real Rust functions (`tests/rust/agentbridge_task.rs`, every `PatternKind`; agentbridge commit `f064e8df`, polis `97f24d51`) and over a real SLIM node. New `framing_layer` conformance kit (FL-01 to FL-11, `mas-ctl verify --plugin framing_layer agentbridge-task`). The `agentbridge` scheme page now names the origin repository, release and commit, and lists what is not verified (the two golden envelope and certificate vectors do not appear in the Rust tests). It works without an identity layer; its row says `recommends_below: [identity]` (an advice line in the compile header, never a refusal).
- `per_agent_secret: NAME` in the params of an `Identity` record: one secret per agent (`NAME-<agent id, lowercase>`), each made before the run by the `secrets.generate` entry named `NAME`; one line gives a group of any `count` its own keys. Only `mas-ctl` reads it; the runtime sees the plain `{secret: ...}`. Two agent ids that differ only in case are refused.
- Identity capability `issue` (`Issuer.issue() -> {identity id: subject}`, async, idempotent, value-free): the subject a wallet's identities will show, known before a run. `did-key` and `agentbridge` derive their did from the key. The `identity_scheme` kit checks it (IS-55, IS-56).
- Authorization provider `issued`: admits exactly the subjects `mas-ctl` had the identity schemes issue for the agents it bound; one policy row, no list in a manifest, one shared set for any number of agents. `authorizer` kit check AZ-11.
- Plugin type `team_source` (`members(team) -> list of ids`, `PARAMS_SCHEMA`) and the built-in `inline` source: the `team` authorization provider takes `source` as the name of one (built from the new `source_params`) as well as a host service, so a team can be read from a directory or a chat tool by a plugin. Conformance kit TS-01 to TS-07.
- Plugins no longer import each other for shared helpers: `lookup_scheme` moved to `mas.library.standard.lib.identity.registry`; `SlimIdentity`, the HTTP header check and the challenge header helper moved to `library_ioa.utils`.
- `bind.identity` reads what it needs from plugin cards instead of ctl naming them: an identity scheme row declares `key_generator` (the `secret_generator` that makes its key) and the authorizer that takes a plain list declares `subject_list`. A `authorize:` policy on a scheme that cannot `verify` is refused at bind, naming the policy and the scheme. `mas-ctl` checks the chain order (`requires_below`) after the by-name step has put the identity layer on each chain.
- Identity and authorization by name: a Flavour says `bind.identity: did-key` (or `agentbridge`) and `bind.authorize: {committee: {allow: [chair, members]}}`, and `mas-ctl` writes the rest. Each agent gets its own generated key (never shown to the agent), each allowed name becomes that agent's subject, a group is one shared list, an identity layer with `authorize` goes on every chain. `mas-ctl compile` lists the rows in its header. Swapping the scheme is one line.
- Docs: how a key that polis derived becomes the `key` secret of `did-key` and `agentbridge` (identity reference).
- `identity-service-app` secret generator (library-ioa): makes an agent an app of the AGNTCY Identity Service through its Python SDK (child process, `python` names an interpreter that has it) and stores the app's API key; the org key is a secret reference. Use it behind `per_agent_secret`. An app that exists while its secret does not is refused. No badge.
- The identity layer knows no protocol. A protocol says what it carries in a `Carrier` (`CARRIER` on a link or protocol layer, `transport.carrier` on a call transport, `carrier` in the meta of an inbound message), and the layer reads it. A link asks the layers above it who may connect (`Layer.admission`): the identity layer answers from its `authorize` policy, so SLIM no longer builds an authorizer of its own and refuses an `authorize` param (put `authorize` on the `identity` layer). Identity kit check IS-57.
- An agent with many peers no longer puts all of them in the model's prompt or tool list. `spec.communication.roster_inline_max` (default 32, in the Agent schema) is the most addresses (peers plus groups) listed by name. Up to it nothing changes. Above it, an agent with no `send_api` gets `send` and `list_addresses` (the `roster` send API) instead of one `delegate_to_<id>` tool per peer (a design pattern still calls `delegate_to_<id>`; `delegate_to` takes `listed: false` for this), and a `send` entry whose `roster` is `auto` (the new default; was `inline`) points to `list_addresses` and adds it when no `roster` entry is listed. `roster: inline`, `tool` and `none`, and a `delegate_to` named in `send_api`, behave as before. A hub of 5000 workers offers two tools of under 2 KB.
- A run reads the MAS once for all its agents: the bind builds the MAS index once (`ComposedApplication.index()`) and the design pattern and manifest path of each agent come from a table of the agency rows, not a scan. Building the manifests of a star of 1000 workers took 9.9 s and grew with the square of the count; it takes 0.8 s, and 5000 take about 4 s.
- `mas-ctl compile` is linear in the number of agents of a MAS: a star of 5000 workers compiles in under 2 s (1000 took 3 s and 37 MB, it now takes 0.6 s and 1 MB). The MAS is read once for all the agents, and an agent's `communication.groups` lists, per group, the members that are its peers (a send reaches no other), so a leaf in a group of a thousand holds none of them. A compiled agent no longer carries `spec.agency` (the id of every agent of the MAS); nothing read it. An older compiled agent that still has it loads: the schema accepts the key, the run ignores it and warns once.
- A manifest goes through its JSON schema before any other check. `mas-ctl validate` reports the schema errors and stops, so the other checks only see a document the schema accepts. Infra files (once merged) and RuntimeEngine files are validated when loaded, `compile` validates the merged Agent or MAS even without CLI overrides, and an Overlay is validated as written, before it is normalized. The overlay schema accepts `metadata.tags`.
- Secret store `command` (`secrets.store: command`, `secrets.argv`): a secret is the output of a command with `{name}` and `{key}` filled in, no shell, error text dropped. A key kept by another tool is then read where it lives, for example `{secret: agent-key}` over `shadictl get-secret --key {name}`, with no key file.
- The file secret store defaults to the user folder, `$XDG_CONFIG_HOME/mas/secrets` (`~/.config/mas/secrets`), instead of `<workspace>/.mas/secrets`, so one store serves every workspace. A deployment that already has `<workspace>/.mas/secrets` and no user store keeps using it, so an upgrade changes nothing. `mas-lab init` writes the whole `secrets:` block (`dir`, `store`, `allow_loose_permissions`) into a new `config.yaml` (`--local` keeps `.mas/secrets` in the project) and offers it to an existing one that lacks it (a `.bak` copy is kept); `mas-ctl secrets migrate --write config.yaml` does the same. Once `secrets.dir` is explicit the fallback is never consulted.
- `required: true` on a service of a `ServiceBundle`: a start that fails, or a health wait that times out, raises instead of logging a warning (the default is unchanged). See `docs/manifests/infra.md`.
- Fixtures and pipeline services run on one service engine in `mas-ctl` (`mas.ctl.service`): a `ServiceSpec`, a `ServiceProvider` per kind (`process` and `compose` built in, registered under the new plugin type `service`, so a library can add a kind), one pidfile layout (`<output>/.environment/fixtures/<scope>/<name>.json`, pipeline services under the scope `.services`) and one startup reaper. Events, `fixture.log`, ports, health and clock probes, `keep_running` and the reference counts of fixtures are unchanged. Python code that imported `compile_env` / `plain_env` from `mas.lab.benchmark.environment.declared_env`, or the process helpers of `mas.lab.benchmark.environment.fixtures`, imports them from `mas.ctl.service.env` / `mas.ctl.service.procs`.
- A run stops the services it started when it ends: at a normal exit, after an uncaught error, on Ctrl-C, and on SIGTERM or SIGHUP. After a kill, the next batch reaps them. A compose project is recorded and taken down by name, and a record names the run that started it, so another run's live services are never reaped. `mas-ctl service list` and `mas-ctl service reap` do it by hand.
- The observability auto-start of a run (`triggers.observability_backends`) uses the bundle's shared service manager, as `service_start` does, instead of a second manager of its own, and stops only what it started.
- The readiness poll of a service starts at 10 ms and backs off to 0.5 s (fixtures polled every 10 ms; `service_start` every 50 ms up to 1 s).
- A process service of a pipeline writes its output to `fixture.log` (it was discarded), and a leftover one of an earlier run is reaped when the next batch starts, as fixtures are; `docker compose` services start with `--wait` and stop with a timeout.
- A `kind: service` fixture finds its infra bundle in the workspace's `infra/` folder when the experiment has none, as `service_start` does.
- The `gauss` admission now counts the model calls of a lab run. The observability plugin worker started in an empty context, so the records it published never reached the run's event stream and the call meter read zero; it now gets the run's stream. A 128-run experiment no longer stays at `start` runs in flight.
- An LLMProxy infra file with `proxy.api_key` and no `proxy.api_base` is kept, so `OPENAI_BASE_URL` (then `OPENAI_API_BASE`) fills its address as `docs/manifests/infra.md` says. Before, the file was dropped as a whole.
- A MAS overlay that patches `agents.<id>.models` (or another key an agent patch does not take) now says which key is refused, lists the allowed keys and points to an Agent overlay with `target.name`.
- `--override 'experiment.models.main=...'` on `mas-lab benchmark run` now says that a path naming the experiment file is written `experiment:experiment.<path>`, with the corrected flag.
- `mas-ctl chat --trace` and `--trace full` print `usage: prompt=P (cached=C uncached=U) completion=C reasoning=R` under each model response: the prompt is always split into cached and uncached tokens (cached is 0 when the provider reports none); completion and reasoning are left out when not reported.
- `identity-service-badge` (`library-ioa`), a `lifecycle_hook`: on `agent.opened` it issues an AGNTCY Identity Service badge for the agent's card (with its did), using the app key the `identity-service-app` generator stored; it makes no app and keeps no secret.
- Agent directories: a ctl contract `AgentDirectory` (`mas.ctl.directory`: `search`, `publish`, `withdraw`) under the plugin type `agent_directory`. `search` takes a query (`name`, `version`, `author`, `skill`, `domain`; exact, or a glob) and returns the agent records with their id, authors, skills, domains and A2A url and card, so a MAS can find the agents a directory lists. `agntcy-dir` (`library-ioa`, optional extra `directory`) wraps the official `agntcy-dir` Python client with a deadline on each call and a secret-referenced token; it reads no environment. The `directory-register` lifecycle hook lists each served agent as an OASF 1.1.0 record on `agent.opened` (replacing what an earlier run left, found by exact name, version and author) and withdraws it on `agent.closed`; `dry_run` builds the record and publishes nothing. Not run against a real Directory. Conformance kit `agent_directory` (DR-01 to DR-11).

## [0.2.0] - 2026-09-30 (release candidate)

### Added

#### IOA, MCP, and A2A first

- `library-ioa` is now the home for protocol-first integration work, with
  explicit MCP client/server bridge support, typed tool adaptation, and the
  `mas-mcp` CLI for serving and invoking tools.
- MCP support is treated as an infra concern rather than a rewrite of agent
  logic: the same agent manifest can be paired with distinct infra adapters for
  local execution or remote MCP tool access.
- A2A agent exposure and delegation are supported through the runtime and CLI,
  with `mas-ctl serve --protocol a2a` and the `a2a` client commands for card
  lookup and direct peer messaging.
- `library-skills` provides the agentskills.io-compatible skill layer, with
  swappable execution backends and progressive skill disclosure.

#### HITL and user communication

- First-class human approval gates and user communication contracts are now part
  of the runtime boundary, enabling structured prompts and requests without
  coupling agent logic to a specific UI implementation.
- Runtime and session plumbing now preserve explicit user-facing signal handling
  across tool calls and delegation boundaries, which is a key requirement for
  production-style conversational workflows.

#### Manifest and governance improvements

- `mas-ctl compile` can emit the fully-resolved agent or MAS spec after overlays
  and library substitutions are applied.
- Semantic validation and tighter overlay validation improve manifest safety and
  help catch invalid cross-field references before execution begins.
- Core governance and plugin wiring continue to harden around explicit registry
  declarations rather than implicit environment behavior.

#### Runtime and observability

- LLM traces and execution metadata remain central to the framework and are
  increasingly used to debug delegation, tool routing, and provider-level
  edge cases.
- The runtime continues to harden around provider compatibility, malformed tool
  arguments, and trace fidelity for long-running multi-agent runs.

#### Protocol compliance results

- Official MCP conformance results show `92.9%` of required checks passing for
  revision `2025-11-25` and `98.3%` for the newer, stricter stateless revision
  `2026-07-28`.
- Deterministic A2A testing across JSON-RPC, HTTP+JSON, and gRPC passed `99/99`
  executed requirements, for a `100%` executed-test pass rate. The official TCK
  maps `79.8%` of the specification; `25` requirements were not exercised
  because no corresponding TCK tests currently exist. This is a test coverage
  limitation, not a reported failure of those implementation areas.

#### Docker image and release artifacts

- The GHCR-backed release pipeline now builds and publishes both the UI and
  backend container images for tagged releases via
  `.github/workflows/docker.yml` and `.github/workflows/build-push-ghcr.yaml`.
- Release images are published under `ghcr.io/ioc-project/mas-lab/ui` and
  `ghcr.io/ioc-project/mas-lab/backend`, using a tag scheme derived from the
  release version and commit SHA. This keeps the Docker image in lockstep with
  the package release.
- The release documentation and image references were refreshed after the branch
  rebase so the release notes match the current upstream Docker workflow.

### Changed

- Protocol integration is treated as an infra-layer concern instead of a change
  to agent business logic.
- Runtime control flow continues to separate model selection, tool access, and
  governance policy so the same workflow can run locally or through a protocol
  adapter without rewriting the agent.
- Project tooling and validation now expect explicit registry and manifest
  declarations for optional capabilities, which makes the environment more
  deterministic and easier to audit.
- The release branch was rebased onto the current upstream `main`, and the
  release documentation and Docker release notes were reconciled to match the
  state of the branch at the time of the cut.

### Fixed

- Tool-call recovery, malformed tool handling, empty-result preservation, and
  history-trimming edge cases continue to be corrected in the runtime.
- Manifest resolution and relative-path safety around library refs and overlays
  are validated before execution.
- Runtime traces are now more reliable for delegations and session-scoped
  execution flows.

### Deprecated / Breaking

- `spec.llm` is no longer the preferred configuration surface; model config is
  expected to live in the explicit model-slot structure instead of the legacy
  top-level field.
- Implicit plugin availability is reduced in favor of explicit registry-driven
  registration, so the environment must declare what is required for a run.

## [0.1.0] - 2026-06-15

Initial public release.

### Added

- Declarative YAML agent and MAS specifications with overlays and runtime
  contracts.
- A stateful runtime with session/task tracking, observability, and governance
  hooks.
- `mas-ctl` commands for chat, validation, and MAS execution.
- Reproducible lab and benchmarking workflows, plus the standard library and
  sample assets.

### Changed

- Established the core contract-driven execution model and the multi-package
  architecture used by the project today.

### Fixed

- Early runtime issues and compatibility gaps were resolved as the initial OSS
  cut moved from prototype to reusable framework primitives.

---

[0.2.0]: https://github.com/ioc-project/mas-lab/releases/tag/v0.2.0
[0.1.0]: https://github.com/ioc-project/mas-lab/releases/tag/v0.1.0
