<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# mas-lab-benchmark-run(1)

## NAME

`mas-lab benchmark run` — Execute an experiment YAML

## SYNOPSIS

```text
mas-lab benchmark run [OPTIONS]
```

## DESCRIPTION

Execute an experiment YAML.

## OPTIONS

| Flag | Meaning |
|------|------|
| `EXPERIMENT_YAML` | Positional argument. |
| `--force` | Force a new run even if a previous run exists (Makefile --force semantics). |
| `--override` | Schema-validated experiment override (repeatable). Applied to experiment.yaml before -x overlays and --pipeline attachments, so an overlay can supersede it. |
| `--resume` | (Deprecated) Resume an interrupted run — default behaviour now. |
| `--run` | Resume this run: its folder name under the labs root, or its path. |
| `--progress`, `--no-progress` | Show real-time progress bar. |
| `--dry-run` | Validate config and show what would be executed without running. |
| `--max-runs` | Override n_runs from YAML. |
| `--limit-scenarios` | Limit to first N scenarios. |
| `--scenario-id` | Run only the scenario with this ID. |
| `--dataset-item` | Run only the dataset item with this ID. |
| `--run-plan` | Run only the runs a run-plan file names (see `mas-lab benchmark runs plan`); a CI shard. |
| `--sample-scenarios` | Randomly sample N scenarios. |
| `--single-run` | Run exactly 1 scenario for quick pipeline testing. |
| `-o`, `--output-dir` | Output directory for benchmark results. |
| `--trace-cache` | Override trace-cache directory (CLI > YAML > MAS_TRACE_CACHE > $XDG_CACHE_HOME/mas/traces). |
| `--data-cache` | Override step-cache directory (CLI > MAS_DATA_CACHE > <output_dir>/.cache). Use a shared path to reuse computed pipeline outputs after benchmark import. |
| `--force-lock` | Force break existing lock. |
| `--flavour` | Runtime flavour name resolved to <experiment_dir>/flavours/<name>.yaml. Defaults to experiment's default_flavour, then 'local'. |
| `--control` | Attach a kind: Control file (observability set and governance set) to the session, the way a Flavour spec.control row does. REF is a path, pkg://… or a library ref. SELECTOR is $all (default), $entry, agent or group ids, or the same agent path as --override (.mas.agent[id] / .mas.agent[*]). |
| `--infra` | Infra bundle name resolved to <experiment_dir>/infra/<name>.yaml. Selects which infrastructure services (OTel collector, storage, …) are provisioned by service_start / service_stop pipeline steps. Defaults to experiment's default_infra (opt-in, no default). |
| `--scheduler` | Registered scheduler id; overrides YAML schedule.plugin. |
| `--set` | Override a pipeline step config key from the CLI. Format: STEP_TYPE.key=value (e.g. --set export_otel.destination=mock). Value is auto-coerced: 'true'/'false' → bool, integers → int. Can be repeated for multiple overrides. |
| `--pipeline` | Attach a pipeline YAML after experiment hooks (same order as repeated flags). Format: run:post:kg:pipelines/native-to-kg.yaml or run:kg:pipelines/native-to-kg.yaml (phase defaults to post). Levels: run, item, scenario, experiment (deprecated aliases: test = item, application = experiment). |
| `-x`, `--experiment-overlay` | Apply an experiment overlay before running. Overlays deep-merge into experiment.yaml (RFC 7386 merge patch): mappings merge, but lists (run.post, experiment.post, …) are REPLACED, so an overlay that sets a hook list must carry the full desired list. Multiple -x flags are applied in order. Paths are resolved relative to experiment.yaml's directory. |
| `-b`, `--background` | Submit via controller daemon and return immediately (print worker id). |
| `--clean-stale` | Remove benchmark output for scenarios no longer in the experiment YAML (and unreferenced trace-cache entries when enabled in config). |
| `--isolation thread\|process` | Where the controller runs the job, for this command only. `thread`: in a thread of the daemon; two jobs with different settings run side by side. `process`: in a child process of its own (own module state; `cancel` kills the whole process group). A job with its own working directory always runs in a process. Without the flag the order is: `--override workspace:runtime.isolation=...`, then the `runtime:` block of `config.yaml`, then the `isolation` of the RuntimeEngine files in `runtime_refs` (or `MAS_RUNTIME_REFS`), then `thread`. Example: `runtime: {isolation: process}` in `config.yaml`. |

## SEE ALSO

- `mas-lab benchmark`
- `mas-lab benchmark list`
- `mas-lab benchmark show`
- `mas-lab benchmark update`
- `mas-lab benchmark rename`
- `mas-lab benchmark migrate`
- `mas-lab --help`
