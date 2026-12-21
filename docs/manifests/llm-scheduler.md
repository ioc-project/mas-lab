<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# LLM scheduler

Pace live LLM calls with the **`llm_scheduler` infra middleware** — the same
pipeline slot as `llm_cache`, stacked **inside** the cache so replay never
waits on a rate limit.

Attach `kind: InfraMiddleware` (`standard:llm-scheduler`) or the bundle
`standard:llm-proxy-paced` (cache → scheduler → OpenAI). First merged pipeline
entry is outermost: list cache before the scheduler.

**Prerequisites:** Tutorial 0 (`task install`, `.venv` on `PATH`).

---

## Why this sits after routing and after cache

`llm_cache` is common (one step on the live engine). The router then selects a
leaf, and that leaf's pipeline — including `llm_scheduler` — runs in front of
the provider. The limiter therefore sees the model and endpoint routing already
chose.

Do not pace cache lookups. A hit is local I/O; only a miss should acquire a
live slot:

```text
pipeline: [ llm_cache, llm_scheduler, <provider> ]

invoke: llm_cache → LiveLlmEngine → router → llm_scheduler → provider
```

Cache hits return before `llm_scheduler.invoke`. Misses (runtime `LLM_CALL`
and pipeline / LLMaaJ live completions) share one file-backed store so
multithreaded and multiprocess workers cannot DDoS the provider.

---

## What is limited

| Knob | Default | Meaning |
| --- | --- | --- |
| `max_in_flight` | `8` | Concurrent live requests per bucket. `0` = no in-flight cap. |
| `requests_per_minute` | `0` | Token-bucket RPM. `0` = concurrency-only. |
| `burst` | `0` | Token-bucket size in calls. `0` holds a minute of calls (a burst of that many passes at once); `1` spaces calls evenly at `requests_per_minute`. |
| `keys` | `[provider, model]` | Bucket dimensions. |
| `user` | `default` | Label when `keys` includes `user`. |
| `timeout_s` | unset (wait as long as it takes) | Longest wait for a slot before `TimeoutError`. |
| `state_path` | `$XDG_CACHE_HOME/mas/llm_scheduler.json` | Shared JSON + sibling `.lock`. Unix uses `flock`; Windows is process-local. Crashed holders drop when the pid dies. Waiters raise `TimeoutError` after `timeout_s`. |

A refused call (HTTP 429 / rate limit, or a call the retry layer already
re-issued) lowers the in-flight cap; a clean call raises it back toward
`max_in_flight`. A streak of refusals pauses the bucket for `cooldown_s`.
That is what a gateway or load balancer sees. `retries: 0` on the retry
layer turns the same refusal into a classified failure of the call.

A call waits for its token until it is due. With `timeout_s` set, a call that waits longer fails with `TimeoutError`; it is never
released in a burst. So `timeout_s` is the bound on the delay pacing may add to one call. Unset, there is no bound.

`keys` chooses the policy grain:

| `keys` | Effect |
| --- | --- |
| `[provider, model]` (default) | One ceiling for that model on that host, shared by every runtime, pipeline, and experiment on this machine. |
| `[provider]` | One ceiling for the whole provider (all models). |
| `[provider, model, user]` | Fairness across callers. Set `user` (experiments default it to the experiment name; `MAS_LLM_SCHEDULER_USER` overrides it). |

Per-run isolation is the wrong default: eight parallel runs of the same
experiment would each think they own eight in-flight slots. Leave `user` out
of `keys` for a global cap; add it when two evaluations must share the GPU
fairly.

---

## Pacing the rate, with admission

[Admission](admission.md) decides how many runs start; it never delays a call, so against a low rate limit it
keeps a margin and fills only part of it (about 40% of a 15 calls/s limit). Pacing delays the calls a little and
fills most of it. The two work together when the scheduler is set to the rate and admission measures the calls
offered to it:

```yaml
# infra pipeline step                       # experiment
llm_scheduler:                              admission:
  requests_per_minute: 900   # 15 calls/s     plugin: gauss
  burst: 1                   # even spacing   params: {target: 15, sigmas: 0}
  max_in_flight: 0           # rate only
  timeout_s: 5               # delay bound
```

The paced calls leave at most at the rate, so the endpoint sees no burst whatever the callers do, and the margin
(`sigmas`) now trades delay, not refusals. Simulation (a per-second limit of 16 calls/s that blocks the client
for a while after an overshoot, 300 runs of about 30 s, calls at random, a start-up burst), pacing at 15 calls/s:

| | Utilisation | Batch time | Added wait per call | Runs lost |
|---|---|---|---|---|
| no pacing, `sigmas: 4` | 38% | 1026 s | none | 0 |
| no pacing, `sigmas: 3` | 39% | 773 s | none | 93 (one block) |
| paced, `sigmas: 0` | 76% | 439 s | mean 0.2 s, p99 0.6 s | 0 |
| paced, `sigmas: 1` | 63% | 606 s | mean 0.07 s, p99 0.3 s | 0 |
| paced, `sigmas: 2` | 51% | 823 s | mean 0.04 s, p99 0.2 s | 0 |

The wait grows as the offered load nears the rate, and it lengthens the runs' wall time by that much per call.
A batch prints what pacing cost (`pacing: 4210 calls paced, mean wait 0.12 s, 3 waited over 1 s`); if the mean
is more than you accept, raise `sigmas` in `admission`. The count is kept in the shared store, so it includes the
calls of process workers. Without `max_in_flight: 0` the in-flight cap (default 8) still limits concurrency.

---

## Runtime and pipelines share the limiter

Each leaf wraps its own `llm_scheduler` instance. `max_in_flight` on that
step applies to that destination only. Agent `LLM_CALL` acquires with the
instance policy. Judge HTTP (`install_openai_llm_service` / `llm_slot`)
installs the scheduler step of the leaf the judge **model** routes to, not
the first leaf in the merge.

Cache hits on either path never acquire a slot.

---

## Sample refs

| Manifest | Ref | Purpose |
| --- | --- | --- |
| Scheduler | `standard:llm-scheduler` | In-flight 8, no RPM, keys `[provider, model]` |
| Provider + cache + pace | `standard:llm-proxy-paced` | `InfraBundle`: cache, then scheduler, then OpenAI |

```bash
mas-ctl chat agent.yaml --infra-ref standard:llm-proxy-paced
```

Or stack refs (cache first):

```bash
mas-ctl chat agent.yaml \
  --infra-ref standard:llm-cache \
  --infra-ref standard:llm-scheduler \
  --infra-ref standard:openai
```

Env overrides (last-minute only, same as other `MAS_LLM_*` knobs; the stable form is the layer params above, and the order is setting, then params, then default). Only the `mas-ctl` and `mas-lab` entry points read these variables, once, into the job's run settings (`mas.runtime.settings`); a setting wins over the step's `params`. The runtime and the plugin never read the environment, so two jobs in one process can pace differently. A host that embeds the runtime runs each job under `settings.using({...})` with the same names:

| Variable | Overrides |
| --- | --- |
| `MAS_LLM_MAX_IN_FLIGHT` | `max_in_flight` |
| `MAS_LLM_RPM` | `requests_per_minute` |
| `MAS_LLM_SCHEDULER_USER` | `user` (a lab run sets it to the experiment name when no setting gave one) |
| `MAS_LLM_SCHEDULER_PROVIDER` | `provider` |
| `MAS_LLM_SCHEDULER_STATE` | `state_path` (the command-line setting overrides the spec `state_path` param) |
| `MAS_LLM_SCHEDULER_MODEL` | model name used for the bucket when the engine reports none |

---

## See also

- [LLM cache](llm-cache.md) — stack cache outside this middleware
- [Infra manifests](infra.md)
- Plugin: `mas.library.standard.plugins.infra.llm_scheduler.LlmSchedulerMiddleware`
- Params schema: [`infra-llm-scheduler-params.schema.yaml`](../schemas/runtime/fragments/infra-llm-scheduler-params.schema.yaml)
- Store: `mas.library.standard.lib.llm_scheduler` (library-standard, next to the plugin)
