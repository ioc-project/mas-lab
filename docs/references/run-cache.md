<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# How the run cache works

`mas-lab benchmark run` keeps every run it makes. When the same run comes again, it reuses the stored run instead of calling the model. This page says what "the same run" means, where the files are, and how to clean, force or freeze them.

A tiny example. Run an experiment twice:

```bash
mas-lab benchmark run experiment.yaml   # runs every item, stores each run
mas-lab benchmark run experiment.yaml   # nothing changed: every run is a hit, no model call
```

The second command prints `cached:<hash>, skipping` for each run.

## Two caches: never mix them

MAS Lab has two caches. They are separate stores with separate switches.

| | Run cache (this page) | LLM response cache |
| --- | --- | --- |
| Stores | one whole run: its result, its events, its spans | one model response per request |
| Key | the run hash (below) | the model request |
| Switch | `bench_emulation.runtime.cache` in the experiment | the `llm_cache` infra middleware |
| Default place | `$XDG_CACHE_HOME/mas/traces/` | `$XDG_CACHE_HOME/mas/llm_cache.json` |
| Docs | this page | [LLM cache](llm-cache.md) |

A run-cache hit skips the whole run, and the LLM cache is not asked. A run-cache miss runs the MAS, and then each model call may hit the LLM cache. The older docs call the run cache the *trace cache*; it is the same store.

## The run hash

Each run has a run hash: 20 hex characters. Runs with the same hash share one cache entry, the folder `<trace-cache>/<run hash>/`.

The hash covers what the run executes:

- **The loaded manifest**, with the files it names read in: tool files (`spec_tools` refs), the role text (`context.role` refs), and every `.md` file of a `skills_dir`. Machine paths are left out.
- **The compiled Agent or MAS**, as `mas-ctl compile` gives it (each compiled agent of a MAS), with the scenario's overlays and the run's `.mas` and `.agent` overrides.
- **The plugins and skills the documents name.** A plugin with a version counts by name and version. A plugin without one counts by the content of its module file (every `.py` file of its package, when the module is a package). A skill whose `SKILL.md` declares a `version` counts by name and version; one without counts by the content of its folder.
- **The run input**: the dataset item's inputs, with the scenario's `inputs` and `expectations`.
- **The item id and the run index** (`r1`, `r2`, ... are different runs).
- **The flavour**: every field that is not a secret, except `name`, `description`, `telemetry`, `bind`, `observability`, `agent_comm` and `tools`. A Control list counts by the content of each Control. The effective model name is added.
- **The infra**: the infra refs, the LLM proxy settings, the runtime engine, the run's `.infra` overrides, and the content of each infra file. With `trace_cache_portable: true` the infra is left out, so a published cache hits on any endpoint.
- **The environment** of the run (experiment, scenario and item), with the content of the script files its fixtures run.
- **All run overrides** (`--override`).
- **The emulation**: `infra` modes, `transport`, `intercept` and `faults`. Not the cache policy: a forced or disabled run executes the same thing.
- **The model seed** (`seed` plus the run index) and the **experiment models** (the default model and the slots).
- **The checkpoint** a run loads, by the content of the file.

The hash leaves out what does not change the run: the experiment name, the scenario id, the benchmark id, times, and secrets. Two scenarios with the same configuration share one entry.

Example: you edit the role text of one agent. Its compiled agent changes, so its hash changes, and the runs that use it run again. The other scenarios still hit.

### What the hash does not cover

The hash only sees what the manifests name. It does not see:

- **MAS Lab itself**: the runtime, `mas-ctl` and the lab code that run every agent.
- **Helper modules a plugin imports.** Only the plugin's own module (or package) is read. A change in a shared helper module is not seen.
- **A versioned plugin's code.** A plugin with a version counts by its version. Change the code without a new version and the hash stays the same.
- **System plugins the manifest does not list.** A default system plugin that loads without being named is not in the hash.
- **Anything read while the run runs**: files a tool opens, a web page, a database, an environment variable, the model provider itself.

What to do about it:

- One run: `mas-lab benchmark run experiment.yaml --force` runs everything again.
- A MAS Lab bug fix: entries keep the build that wrote them (below); use `--force` or `benchmark clean` for the ones the bug touched.
- Runs you trust: freeze them (below), so nothing replaces them.

### The MAS Lab build of an entry

A live run writes the MAS Lab build that built the entry in its `run.json`:

- `mas_lab_version` is the installed package version (for example `0.2.0`).
- `mas_lab_commit` is the build hash: a 16-character SHA-256 prefix of the contents of the `.py` files of the `mas.lab` and `mas.runtime` packages, computed once per process. The key keeps its old name for compatibility. MAS Lab does not use git, so two installs of the same source have the same build hash, and an edit to that source changes it. It is `unknown` when the source cannot be read.

It is a record, not a gate. A newer MAS Lab always reuses an entry an older one built, so the version only grows and nothing warns about it. You use it after the fact: when a bug is found in some build, `mas-lab benchmark show RUN` tells which entries of a results folder were built by it, so you know whether your results are affected and which to rerun with `--force`.

```text
Cache: 12/12 runs available (100%)
MAS Lab: 0.2.0-37-ge5fdf686 (e5fdf686a1b2): 8 runs, 0.2.0-52-g1c2d3e4f (1c2d3e4f5a6b): 4 runs
```

## Cache policies

Set the policy in the experiment:

```yaml
experiment:
  bench_emulation:
    runtime:
      cache: content-addressed   # or disabled, or forced
```

| Policy | Reads the entry | On a hit | On a miss |
| --- | --- | --- | --- |
| `content-addressed` (default) | yes | reuses the entry, writes nothing in it but the run folder's ref | runs the MAS and writes the entry |
| `disabled` | no | (no hits) | runs the MAS and replaces the entry |
| `forced` | yes | reuses the entry | no run: the row fails with `emulation.runtime.cache=forced but no cache entry for hash ...` |

A hit needs a complete entry: a non-empty `traces/events.jsonl` and a `result.json` whose `status` is `ok`.

Two exceptions to the table: a frozen run is a hit under every policy, and in one batch two runs with the same hash run once when the first succeeds (the second waits for it and reuses its entry).

## Force and freeze

`--force` and freeze do opposite things.

`mas-lab benchmark run experiment.yaml --force` runs every run again:

- It empties the results folder first. It keeps `metadata.yaml`, `.cache`, `_repro` and frozen runs.
- Each run is a miss. A live run empties its entry when it starts, so the entry then holds only this run.

`mas-lab benchmark freeze RESULTS_DIR` keeps runs you trust:

- Each run folder under `RESULTS_DIR` whose run finished `ok` gets a frozen ref in its entry.
- `benchmark run` keeps a frozen run as a hit, even with `--force`, a disabled cache, a changed run hash or a new MAS Lab. It writes nothing in its folder.
- An entry with a frozen ref is reused by every run with its hash and never emptied.
- No clean removes a frozen run or its entry.
- Frozen runs are uncommon and can skew results, so they are never silent: every `benchmark run` that meets one logs a warning with the count and the first runs, and `benchmark show` prints one for the results folder.

`mas-lab benchmark unfreeze RESULTS_DIR` turns the frozen refs back into plain refs. Man pages: [freeze](https://github.com/ioc-project/mas-lab/blob/main/lab/docs/cli/benchmark-freeze.md), [unfreeze](https://github.com/ioc-project/mas-lab/blob/main/lab/docs/cli/benchmark-unfreeze.md).

```bash
mas-lab benchmark freeze ~/.local/share/mas/labs/my-experiment
mas-lab benchmark unfreeze ~/.local/share/mas/labs/my-experiment
```

## Refs and cleaning

Several results folders can use one entry: two experiments with the same runs, two scenarios with the same configuration. The entry keeps one **ref** per run folder that uses it, in `<entry>/refs/`. Nothing else counts who uses an entry.

- A run writes its ref when its run folder points at the entry, on a live run and on a hit.
- A ref is live while its run folder exists and points at this entry. A dead ref is deleted when it is read.
- An entry is removed only when no live ref is left.
- A frozen ref is a ref of kind `frozen`.

Example: experiments A and B share entry `3f1c...`. `mas-lab benchmark clean A/experiment.yaml` removes A's run folders and A's refs. The entry stays: B's ref is live. Cleaning B then removes the entry too.

What each command does:

| Command | Run folders | Entries |
| --- | --- | --- |
| `benchmark run --force` | deletes them (frozen ones stay) | kept; each is rebuilt by its run |
| `benchmark clean EXPERIMENT_YAML` (`--scenario`, `--dry-run`) | deletes them (frozen ones stay) | removes each one left with no live ref; `--keep-traces` keeps them all |
| stale-scenario clean (`--clean-stale`, or `mas_lab.benchmark.clean_stale_outputs: true`) | deletes the folders of scenarios no longer in the experiment, unless they hold a frozen run | removes each one left with no live ref, when `mas_lab.benchmark.clean_stale_trace_cache` is `true` (the default) |
| `benchmark step restart` | deletes the run folder; refuses a frozen run | empties the entry (its refs stay) so the run really runs again; refuses a frozen entry |
| `benchmark runs merge` | a replaced run folder drops its ref; a merged one becomes a ref; a frozen one is kept | kept |
| UI experiment delete | deletes the experiment; refuses one with frozen runs | removes each one left with no live ref |
| `benchmark export` / `import` | an imported run folder becomes a ref | refs are not exported |

## Where the files live

The run cache folder is the first of:

1. `--trace-cache` on the command line
2. `trace_cache_dir` in the experiment
3. the `MAS_TRACE_CACHE` environment variable
4. `<cache_dir>/traces`, with `paths.cache_dir` in the project `config.yaml`, else `cache_dir` (or `paths.cache_dir`) in the user `$XDG_CONFIG_HOME/mas/config.yaml`
5. `<data dir>/trace-cache`, when `MAS_DATA_ROOT` or `MAS_LAB_DATA` is set
6. `$XDG_CACHE_HOME/mas/traces` (`~/.cache/mas/traces` by default)

`mas-lab config` prints the folder in use. See [config.yaml](config.yaml.md).

A results folder and the run cache look like this:

```text
~/.local/share/mas/labs/my-experiment/      the results folder
  results.csv
  baseline/item1/r1/                        a run folder
    run_info.json                           which experiment row used which entry, and when
    result.json                             a copy of the entry's result.json
    .run_ref                                the run hash: the entry this folder uses
    traces -> <trace-cache>/<hash>/traces   a link into the entry

~/.cache/mas/traces/<hash>/                 a cache entry
  run.json                                  what was run, and the MAS Lab that built it
  inputs.json                               the run input
  result.json                               what the run produced
  traces/events.jsonl                       the run's events
  traces/otel_sdk_spans.jsonl               its spans, when telemetry is on
  traces/environment.jsonl                  the environment's records, when the run has one
  checkpoints/                              named checkpoints, when the scenario publishes them
  refs/<digest>                             one ref per run folder that uses the entry
```

The files:

- `run.json`: `run_hash`, `created_at`, `item_id`, `run_idx`, `model`, `api_base`, the first `prompt`, `model_seed`, `mas_lab_version`, `mas_lab_commit`, and `mas` (app, app version, manifest and overlay). Written when a live run starts.
- `inputs.json`: the whole run input. Written when a live run starts.
- `result.json`: `status` (`ok` or `error`), `elapsed_ms`, `error`, `attempts`, `output` (the answer the lab scores) and `executed_at`. Written when the run ends.
- `refs/<digest>`: the run folder's path relative to `refs/`, the kind (`ref` or `frozen`) and when it was written. The name is a digest of the run folder's path.
- `run_info.json` (in the run folder): `run_hash`, `experiment`, `scenario`, `item_id`, `run_idx`, `status`, `elapsed_ms`, `recorded_at`. Each experiment keeps its own; the entry never holds one.

An entry says what was run. Who used it is in the run folders and the refs.

## A failed run

- A live run empties its entry when it starts. Each retry attempt starts from an empty entry again.
- The entry then holds the failed run: `result.json` with `status: error`, the error and the last attempt's events.
- The run folder gets the same `result.json`, and `run_info.json` says `status: error`.
- A failed entry is never a hit: the next `benchmark run` runs it again, without `--force`.
- A failed run cannot be frozen.

## Troubleshooting

**I changed something and the run did not run again.** The change is outside the hash: a helper module, a versioned plugin's code, MAS Lab itself, or a file read at run time. Run with `--force`, or give the plugin a new version.

**Every run ran again.** Something in the hash changed for every run: a shared overlay, the infra, the flavour, the models or the seed.

**`emulation.runtime.cache=forced but no cache entry for hash ...`.** The `forced` policy found no complete entry: none was built, or the run failed. Build it once with `content-addressed`.

**`frozen run ...: its run-cache entry ... is missing or incomplete; it runs again`.** The frozen run's entry was deleted or broken. The run runs again; freeze it again when it is good.

**`benchmark clean` kept an entry.** Another results folder still uses it. Its refs are in `<entry>/refs/`; each names a run folder relative to that folder.

**`step restart` refuses a run.** The run, or its entry, is frozen. Run `mas-lab benchmark unfreeze` on the run folder first.

**The UI cannot delete an experiment (409).** It has frozen runs. Unfreeze them first.

**I moved a results folder.** Its refs name the old place, so they are dead, and its runs are no longer frozen. The next `benchmark run` writes new refs on its hits. Freeze the runs again.

**Run folders written before refs existed.** They have no ref until their next `benchmark run`. Until then a clean of another results folder does not see them, and may remove an entry they use. Run each experiment once (all hits) to write their refs.
