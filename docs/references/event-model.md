<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Observability event model

The runtime records what a run did as an **announced stream** of self-contained
records, not as a query interface. *Observability* here means recording a run
so you can inspect it later. Native events can later become
[OpenTelemetry](../standards/opentelemetry.md) spans.

## Why a stream

Every call the runtime makes for an agent crosses a boundary in the same
shape: a governance check before the call, the call itself, and a governance
check after. *Governance* is the policy layer that approves or blocks a call.
The call can be a tool invocation, a model call, or a memory read or write.

Each crossing is worth recording. A downstream consumer needs to know what
made governance decide as it did, what a human answered when asked, and what
the runtime did when a call failed and was retried or abandoned.

Two designs can make that information available:

- A **query store** answers questions on request. A later reader asks "what
  did governance decide for this call" and gets an answer.
- An **announced stream** writes a self-describing record the moment a
  crossing occurs. Interested readers subscribe to the stream or read it later.

The runtime writes one record when the crossing happens. Nobody asks for it
again. Every record carries a *correlation id*. All records produced by the
same call share it. To get the whole story of one call, a reader collects
every record with that id, in write order. Nothing needs to be requested in
advance. Nothing needs a live system to answer.

**A run outlives its process.** People inspect a benchmark result in a code
review weeks later. They reconstruct an incident months later. They compare a
lab result with a previous one that has no running process. A written record
survives all of these.

**Several readers want to know what happened, and they do not coordinate.** A
file for later inspection, an external monitor, and a plot built from run
history may all read one call's outcome. A stream lets each read independently.
A query interface would force all of them to exist and coordinate while the
call is still running.

**Self-contained does not mean disconnected.** Each record is small and
describes one crossing, not the whole call. The correlation id ties it to
everything else the call produced. The context handed to a model call is its
own small record, linked to the call it feeds. A governance decision is its
own record, linked to the call it gates.

## What each record carries

A record carries the minimum it needs to stand alone: the kind of crossing,
when it happened, and which call it belongs to. Record what would be lost the
instant the moment passes, and leave the rest to the reader.

- A governance outcome carries the decision and a short human-readable reason.
- Anything a reader can compute from the stream stays out of the record
  (a chain of retries, or a call that a human approved).

The runtime writes crossings that an earlier version dropped:

- `hitl.resolve` carries the resolution and the answer. HITL means human in the loop.
- `governance.decision` carries the decision and reason, plus any failure class and retry count.
- `boundary.error` records a call abandoned at the boundary.

A stream of small, correlation-linked records already has the shape of a
graph. Each record is a node. Correlation ids, with the parent and child
structure of nested calls, are the edges. A consumer that wants a graph view
needs a translation step, not a change on the recording side.
[Tutorial 9](../tutorials/09-kg-scope/README.md) is that translation.

## Implementation

As of v0.2.0 the model is implemented as follows.

- **Record type.** `ObservabilityEvent` (`mas.runtime.schema.observability`) is a frozen record with `seq`, `kind`, `phase`, `machine_id`, `correlation_id`, `policy_name`, `actor_id`, `attribution_code`, and a free-form `payload`. `ObsEventKind` enumerates the crossings: `boundary.egress`, `boundary.ingress`, `governance.decision`, `hitl.request`, `hitl.resolve`, `engine.io`, `engine.io.return`, `client.response`, `boundary.error`, `context.steer`, `context.mutation`, `context.assembled`, `cache.lookup`, `envelope.activity`, and `control`.
- **Recorder.** `ObservabilityOperator` (`mas.runtime.boundary.obs.operator`) writes one record per crossing as the kernel driver processes it. The model-call context is its own `context.assembled` record, linked by correlation id to the call it feeds.
- **Projection.** `boundary_event_to_transition()` (`mas.runtime.boundary.obs.transition`) projects each record to a `TransitionEvent`. It adds `agent_id`, `session_id`, `task_id`, `call_id`, `parent_call_id`, and `upstream_correlation_id`. These are the parent and child edges described above.
- **Live stream.** `EventStream` (`mas.runtime.boundary.obs.event_stream`) is an in-process publish/subscribe bus. The native observability plugin (`library-standard`, `plugins/observability/native_plugin.py`) publishes projected records onto it. Nothing subscribes unless a host or pipeline step does.
- **Written stream.** JSONL emitters write the same records to a file or stdout for later reading: `JsonlFileEmitter`, `StdoutJsonlEmitter`, `FanOutEmitter`, and `NullEmitter` in `mas.library.standard.lib.observability.emit`. `JsonlFileEmitter` keeps one append-mode file descriptor, writes each whole line unbuffered, and closes when the plugin set closes; an emit after close raises. The lab stream log (`LogChannel`) keeps one line-buffered handle per stream and closes it on seal; a publish after `close` raises. How that used to open a file per event, and how it limits scaling: [Lab run throughput](lab-throughput.md).
- **Records that are not transitions.** `ObservabilityPlugin` (`mas.runtime.boundary.obs.observability_plugin`) has two inputs: `on_transition(event)` for a kernel transition, and `on_record(record)` for any other record a library has to report (an identity event, for instance). A library calls `publish_record(record)` (`mas.runtime.boundary.obs.records`) with a plain dict; the runtime puts it on the live stream and hands it once to `on_record` of every observability plugin bound for the run, with no knowledge of the library. The base class `on_record` calls `write_record(record)`, whose default is one structured JSON line on the `mas.runtime.boundary.obs.observability_plugin` logger, so a plugin that does nothing special still dumps every record. An exporter overrides `write_record` (the native plugin writes the line to `events.jsonl` with `category` taken from the record's `source`; the OTel plugin writes a `Record` point span carrying the kind, source and record as JSON, exported under the `observe_sdk` profile with `extensions` on like any generic kind), and a plugin may override `on_record` itself for a specific treatment of a kind and call `super().on_record(record)` to keep the dump.
- **Transport.** Protocol plugins emit `transport.*` records (`mas.runtime.schema.transport.TransportEvent`) onto the same JSONL stream. They are not kernel Mealy symbols. See [Transport observability](transport-observability.md).
- **Cross-process tail.** `ExchangeHub` (`mas.runtime.boundary.obs.exchange_hub`) fans out driver exchange records to control-protocol subscribers. The host injects it. It is not a process-wide singleton.
- **World around a run.** The lab writes `traces/environment.jsonl` (`custom.environment`): fixtures, triggers, and world actions. That stream is not a kernel crossing. See [environment.md](../manifests/environment.md).

## Related

- [Contracts](contracts.md): where this stream fits among the runtime's other boundaries.
- [CLI observability](../cli/observability.md)
- [OpenTelemetry](../standards/opentelemetry.md)
- [Transport observability](transport-observability.md)
- [Tutorial 8: telemetry](../tutorials/08-telemetry/README.md)
