<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Write an admission plugin

An **admission** plugin answers *may another run start now?* It keeps an experiment under what its
resources accept (an LLM gateway's concurrency or rate limit) without timing distortion: it never holds a
model call, only the start of a run. It is not a [scheduler](scheduler.md), which orders the runs, and not
a queue.

```yaml
experiment:
  schedule: {parallel_scenarios: 32}   # the ceiling no plugin goes above
  admission:
    plugin: gauss
    params: {target: 12, epsilon: 0.00135}   # model calls per second, 3 sigma
```

`fixed` (default) admits `parallel_scenarios` runs at once. `gauss` is a measurement-based admission
control (after Augé, Oueslati and Roberts, 2011). Each `window_s` it reads the rate of model calls, smooths
the rate of one run in calls per run-second (mean `p`, deviation `s`), and admits runs while
`p·n + z·s·sqrt(n) <= target` for `n` runs in flight (independent runs), with `z` the normal quantile of
`1 - epsilon`. The rate of one run does not move when runs are added, so the estimate keeps up while the
experiment ramps. `epsilon` is the chance that a window is over `target`: at 3 sigma and 1-second windows the
plugin settles near half the target, because call counts are noisy; a longer `window_s` smooths them and fills
more. With no call counted the plugin does not grow, and with nothing running it always admits one run. A
refused call lowers `target` to the load it had; it then heals toward the configured value, so one spurious
refusal does not cost the batch.

### Tuning `gauss`

`target` is the rate the endpoint accepts; the plugin keeps `target` minus a margin of `sigmas` standard
deviations. The margin is large when calls are random (a stream of random calls at a mean of `m` per second
varies by `sqrt(m)`), so a low limit is filled only in part:

| `target` | `sigmas` 3 | `sigmas` 4 |
|---|---|---|
| a low limit (about 15 calls/s) | about 45% | about 40% |
| a high limit (about 100 calls/s) | about 75% | about 70% |

(Simulation, 1-second windows, random calls.) This is the price of not pacing calls, not a defect: a margin of
zero means being over the limit half of the time. Choose the margin from what an overshoot costs:

- an endpoint that only refuses the extra calls: `sigmas: 2` to `3`;
- an endpoint that blocks the client for a while after a burst over its limit: `sigmas: 4` or more, and
  `window_s` as short as the endpoint counts. In simulation of a strict per-second limit that blocks for a
  while, `sigmas: 3` lost about a fifth of the runs to a single block and `sigmas: 4` none, where starting every
  run at once (`fixed`) lost them all within seconds;
- a longer `window_s` smooths the measure but hides bursts shorter than the window: use it only when the
  endpoint itself counts over that window.

`growth` bounds the start: a window adds at most that share of the runs in flight (at least one), so a batch
ramps up by steps, each checked against the measure of the one before. New runs make a burst of calls when they
start; this keeps the burst small. After the run, the log says how much of the target was used
(`admission: 120 windows, mean 7.4 calls/s (46% of the target 16.0), highest 15.0, 0.0% of windows above it`).
A low figure with a high margin means the margin, not the plugin, is what keeps the rate down. To fill more of a
low limit, accept a small wait per call: see [pacing the rate](llm-scheduler.md#pacing-the-rate-with-admission).

## Interface

The plugin keeps its own state. The host never asks it for a number: runs wait at `slot()`, and the plugin
wakes them when it has room, on its own timer and when a run ends.

```python
from mas.library.lab.plugins.admission._gate import GatedAdmission

class Cap(GatedAdmission):        # or implement the protocol: start, slot, validate_params
    plugin_id = "cap"

    def room(self) -> int:        # how many more runs may start now
        return self.ceiling - self.in_flight

    def on_outcome(self, status: str, error: str) -> None:
        ...                       # a run left; a gateway refusal has `gateway refused` in `error`
```

`start(ceiling, calls)` is called once: `ceiling` is `schedule.parallel_scenarios`, and `calls()` returns
how many model calls the experiment has started, counted by the host. A plugin measures a rate from it.

## Register it

```yaml
types:
  - admission
plugins:
  - type: admission
    name: cap
    module: my_lab_lib.admission
    class: Cap
```
