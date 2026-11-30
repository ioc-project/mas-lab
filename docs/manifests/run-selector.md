<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Write a run selector

A **run selector** answers *which runs come next?* from a pool of planned runs and,
when it ranks, their scores. A pipeline's `next_runs` step asks it, so a loop that
runs, scores, keeps the best and runs again names its strategy instead of hard-coding it.

```yaml
- name: next
  type: next_runs
  config:
    plugin: successive_halving       # a registered run_selector; unset, the default one
    params: {keep_fraction: 0.5}
```

Builtin selectors:

| Name | Keeps | Params |
| --- | --- | --- |
| `remaining` (`incomplete`) | the runs without a complete result | none |
| `successive_halving` | the best-scoring scenarios | `keep_fraction` (default 0.5) or `keep_n` |
| `score_driven` (`score`) | scenarios scoring at or above the median | none |

`strategy` (for `plugin`), `keep_fraction` and `keep_n` also stay on the step itself, as before; they are passed
only to a selector that takes them.

## Interface

```python
from mas.lab.benchmark.execution.roles import PlannedRun, SelectContext

class TopScenario:
    plugin_id = "top_scenario"
    pool = "all"                  # "incomplete": a batch's unfinished runs; "all": every planned run
    PARAM_NAMES = frozenset()     # params it takes

    def validate_params(self, params: dict) -> None: ...

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        best = max((r.scenario_id for r in pool), key=ctx.scores.__getitem__, default=None)
        return [r for r in pool if r.scenario_id == best]
```

`select` is pure. `ctx.scores` maps scenario ids to scores; a selector that ranks must
refuse a scenario with no score rather than guess one.

## Register it

```yaml
types:
  - run_selector
plugins:
  - type: run_selector
    name: top_scenario
    module: my_lab_lib.selectors
    class: TopScenario
```
