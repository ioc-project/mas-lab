<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Write an executor

An **executor** answers *how a run is run once*: timeout, workers, and which
application runner starts the MAS. It never retries. Whether a failed run
runs again is the [retrier](retrier.md)'s decision.

The batch host still owns cache hits, resume, `result.json`, what-if
checkpoints, and the environment. The executor plugin wraps one MAS invoke.
The application runner id (`executor.runner`) is a different registry: it
picks how one MAS is started inside a run, not which executor plugin runs.

```yaml
experiment:
  executor:
    plugin: native
    timeout: 300
    worker_processes: 1
    runner: native
    params: {}
```

Omit `plugin` and `native` is used. Unknown ids fail at config load with the
registered list. Params are validated then too. `max_attempts` and
`retry_backoff_s` are not executor keys: they are `retry.params.max_attempts`
and `retry.params.backoff_s`.

Timeout, workers, and runner still load from `schedule` for one release, with
an `experiment.schedule.executor` deprecation warning, and are rewritten onto
`executor`. Giving the same host key on both blocks is an error.

## Where a run lives

A run must work wherever it is placed. Two placements exist today, and a run may rely only on what both give it:

| Placement | Setting | What the run shares |
| --- | --- | --- |
| Shared process | `worker_processes: 1` (default) | The batch process: its imports, the batch cache, the import lock. |
| Process per run | `worker_processes: N > 1` (spawn) | Nothing. A fresh interpreter per worker. |

Any other placement (a container, a host, a cluster job) is the second row: it gets its job as plain data and
starts from nothing. So a run imports the plugins its own spec names when it starts (`instantiate_runtime`), and
the batch process imports only what the batch itself uses (pipeline steps, the flavour). A speed-up that holds only
in a shared process (a warm cache, an import done once for all scenarios) must not change what a run does or needs.

Before the first run, the batch refuses a scenario that names a plugin whose library is not installed in the batch
process, listing the scenario, the plugin and the missing module. It reads the plugin names from each scenario's
resolved configuration, not from free text (`description`, `prompt`, `tags`, `id`), and imports nothing to do so.
A worker host with a different set of libraries fails the same way when its run starts.

## Interface

```python
from mas.lab.benchmark.execution.roles import AttemptResult, reject_unknown_keys

class Direct:
    plugin_id = "direct"

    def validate_params(self, params: dict) -> None:
        reject_unknown_keys(params or {}, set(), plugin_id=self.plugin_id)

    def is_complete(self, result_dict, *, status, error=""):
        from mas.lab.benchmark.execution.completeness import invoke_is_complete

        return invoke_is_complete(status=status, error=error)

    async def attempt(self, do_run, *, before_attempt=None) -> AttemptResult:
        ...  # run do_run() once; return AttemptResult(result, status, error, output, fatal=False)
```

`is_complete` must never report an incomplete run as complete. The host
marks that run `error` and the retrier may schedule it again. See
[completeness](completeness.md). `fatal=True` on a result (a failed `pre`
step, for instance) tells every retrier that no retry can repair it. `native` marks a run a gateway refused (`gateway refused` in its error) `fatal` for the same process: a retry would run at the same load. The run ends in `error` with the reason, and `mas-lab benchmark runs retry` runs it in a later round (see [admission](admission.md)).

The plugin never reads the experiment file. It never writes `result.json`.

## Register it

```yaml
types:
  - executor
plugins:
  - type: executor
    name: direct
    module: my_lab_lib.executors
    class: Direct
```

See [experiment.md](experiment.md#executor) for the shipped plugin and host keys.
