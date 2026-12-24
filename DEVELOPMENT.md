# Development

This page explains how to set up a development environment for `mas-lab`. Read it before you [contribute](CONTRIBUTING.md).

Smallest working command after cloning: `uv sync --all-packages`.

Package map: [docs/libraries.md](docs/libraries.md). Documentation layout: [doc map](docs/doc-map.md).

## Getting started

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/). [go-task](https://taskfile.dev/) is optional. It runs the same gates as CI.

```bash
git clone https://github.com/ioc-project/mas-lab.git
cd mas-lab
uv sync --all-packages
export PATH="$PWD/.venv/bin:$PATH"
```

Verify the install:

```bash
mas-ctl --help
mas-lab --help
```

`mas-runtime` is the kernel library. Its console script only prints a pointer to `mas-ctl`. Use `mas-ctl` and `mas-lab` for day-to-day work.

Instead of `uv sync`, you can run `task install-dev`. It installs the packages in editable mode into `.venv`, with the test dependencies.

Configure LLM access for live runs as [Tutorial 0](docs/tutorials/00-environment-setup/README.md) describes: run `mas-lab init`, then export the API key.

## Development workflow

1. Open an issue, or comment on an existing one, before a large change.
2. Create a feature branch from `main`.
3. Make focused changes. Add tests where behavior changes.
4. Run the relevant test suites before you open a PR.
5. Sign off your commits (`git commit -s`). Use a `type(scope): subject` message with a short bullet list of the changes.
6. Open a pull request with a clear description and test plan. Leave the `Signed-off-by` line out of the description: the commit keeps it, and GitHub adds one when it squash-merges. The `PR body` check fails if the description has one.

## Running tests

```bash
# Core packages
uv run pytest runtime/tests/ -v
uv run pytest ctl/tests/ -v
uv run pytest lab/tests/ -v
uv run pytest library-standard/tests/ -v

# Tutorial integration tests (optional, may require API keys)
uv run pytest tests/tutorials/ -v
```

Three libraries (`library-skills`, `library-telemetry`, `library-kg`) have their own `tests/conftest.py`. Run each in a separate `pytest` invocation, for example `uv run pytest library-skills/tests/ -q`.

With go-task installed, use these tasks:

| Task | What it runs |
| --- | --- |
| `task verify-lint` | Lockfile, path literals, Ruff check and format on changed Python. Run this before a push. |
| `task verify-unit` | Local sequential: runtime + ctl + lab core/bench + repo gates |
| `task verify-runtime` | `runtime/tests` (CI job **Runtime**) |
| `task verify-ctl` | `ctl/tests` (CI job **Ctl**) |
| `task verify-lab-unit` | Lab core/bench unit + import-linter (CI job **Lab**) |
| `task verify-repo` | Manifest and CI-script tests (CI job **Repo**) |
| `task verify-coverage` | `verify-unit` with `coverage.xml`, then the 90% changed-line gate (the package floors run in `verify-ctl` and `verify-lab-unit`) |
| `task verify-library` | One library: `LIB=library-standard COV=mas.library.standard` |
| `task verify-controller` | Controller unit tests |
| `task verify-lab-smoke` | Lab smoke + envelope parity + cache invalidation |
| `task verify-golden-runs` | Golden `events.jsonl` fingerprints |
| `task verify-tutorials` | Tutorial CLI tests |
| `task validate` | Experiment dry-runs |
| `task verify-hitl-gate` | Scripted HITL gate |
| `task ci-fast` | `verify-lint` then `verify-unit` |
| `task ci` | Optional sequential run of every `verify-*` task. GitHub does not run this. |
| `task install-hooks` | Pre-push hook that runs `task verify-lint` |
| `task docs-gen` | Regenerate `docs/packages-reference.md`, `docs/plugins-reference.md` and path snippets; commit the result when you touch packages, plugins or path defaults |
| `task docs-serve` | Serve the documentation site locally |

GitHub Actions runs those `verify-*` tasks as separate jobs, not `task ci`. Lint starts immediately. Jobs wait for lint and run in parallel. Path groups (`scripts/ci_paths.py`) skip jobs the diff does not need: a docs PR does not run unit tests; a runtime PR runs **Runtime** (not Ctl/Lab/Repo, and not A2A/MCP or other libraries); each `library-*` tree has its own lint, pytest, and changed-line coverage job. MCP conformance runs when `library-ioa` MCP plugin, tests, or compliance files change; A2A TCK runs for the A2A plugin tree. Both still run every week (`weekly.yml`) and on a published release. Python 3.11 runs on `main` (when any unit part runs); every supported Python version runs weekly and before a release (`python-matrix.yml`, see [Python version support](docs/python-support.md)). Pull requests and pushes to `main` run the same package coverage gate per unit part, with a floor per package (Runtime 90, Ctl 85, Lab 67; raise a floor when coverage rises, never lower it). Python 3.11 is the one gate that only `main` runs.

The merge proof is the GitHub check named **ci-summary** (the repository ruleset on `main` requires that exact name). The PR merge box lists only that check. Lint, unit, library, and the rest are jobs inside the Test workflow on the Actions tab. `ci-summary` stays on "Waiting for status to be reported" until the workflow file is valid and that last job starts. A path flag of true means that job must succeed; skipped is a failure. A path flag of false allows skipped. `changes` and `lint` must succeed.

Before you push, run `task verify-lint` (`task install-hooks` installs that as a pre-push hook). GitHub Actions runs the individual `verify-*` tasks as parallel jobs. `task ci` is optional and sequential; there is no local stamp that substitutes for the GitHub run.

## Running a gate and parallel lanes

`scripts/gate.sh` runs the checks a diff needs, one gate at a time:

```bash
scripts/gate.sh --plan   # what runs for this diff against origin/main, and what is skipped and why
scripts/gate.sh          # run it: literals, Ruff on changed files, the selected tests, no coverage
scripts/gate.sh --full   # every job and every test, once, before handing a unit over
```

- **One gate at a time.** A machine-wide lock (`/tmp/mas-lab-gate.lock.d`) makes a second gate wait and say who holds
  it; a holder that died is taken over. xdist is capped at 2 workers (`--workers` never goes above 2) with
  `--dist worksteal`. Do not start `-n auto` next to another lane: tests with wall-clock limits turn flaky under load.
- **Selection.** It reuses `scripts/ci_paths.py` (which jobs), `scripts/ci_testkit_tests.py` (which testkit tests) and
  `scripts/ci_certify_scope.py` (which plugins to certify), and prints every job it leaves out. A runtime change starts
  nearly every job, as in CI. HITL, dry-run, the demo UI and the compliance suites keep their own tasks.
- **Timings.** Every pytest step prints `--durations=25`, and the gate prints the seconds of each step.
- **Ceiling.** Every test fails after 300 s (`timeout` in `pyproject.toml`). A test that needs longer carries
  `@pytest.mark.timeout(n)`.
- **RAM disk.** When `/Volumes/MASRAM` exists, `.envrc`, `scripts/gate.sh` and the Taskfile put temp folders, bytecode
  and the Ruff and pytest caches there (`scripts/fast_env.sh`); without it nothing changes. These are developer
  settings, not product settings.
- **Certify.** `task certify-all` (`scripts/certify_all.py`) runs two kinds at once (`JOBS=n`
  overrides, with care on a shared machine) and prints the seconds of each kind.

Lanes that run side by side:

- **Changelog.** Do not edit `CHANGELOG.md` in a lane. Add `changelog.d/<lane>-<slug>.md` with one entry;
  `python3 scripts/changelog_merge.py` folds the fragments into `## Unreleased` and deletes them when notes are cut.
- **Ownership.** Keep a `LANES.md` in the coordinating checkout: one line per lane naming the paths it owns. Shared
  append-only files (the changelog above) go through fragments; two lanes that own the same path run one after the
  other.
- **Rebases.** Turn on `git config rerere.enabled true` once per clone, so a conflict resolved in one rebase is
  replayed in the next. A generated file is never merged by hand: take either side and run
  `task docs-gen`.

## Code style

- Use Python 3.11+ with type hints where practical.
- Keep lines to 120 characters (ruff). `task verify-lint` runs `ruff check` and
  `ruff format --check` on the Python a branch changes. Format those files
  before you commit.
- Match the naming and module layout of each package.
- Keep secrets in the secret store (`mas-ctl secrets set`), never in a manifest, `.env` or the shell. Never commit credentials.

## Package layout

Each installable directory has a `pyproject.toml`. The `[project].name` there
is the PyPI wheel name. Do not copy those names into docs or application
code — read them from pyproject (docs: `task docs-gen`; code: `mas._dist`).
The generated [packages reference](docs/packages-reference.md) lists every
package with its dependencies and extras.

## Secrets and credentials

MAS Lab configuration holds secret references (for example `api_key: {secret: openai}`), not secret values. See [secrets](docs/references/secrets.md). Never commit API keys, tokens, or private keys.

## Dependency updates

Update workspace dependencies in `pyproject.toml`, then run `uv sync`. Commit `uv.lock` with the change. `task verify-lock` checks that it is in sync.

Report supply-chain concerns through the private process in [SECURITY.md](SECURITY.md).

## License

Your contributions are licensed under the Apache License 2.0. See [LICENSE](LICENSE).

## Environment variables

Library, runtime and lab code does not touch `os.environ`. Every console entry point (`mas-ctl`, `mas-lab`, the controller daemon and API, the `python -m` services) calls `mas.runtime.entrypoint.install_host_environment()` first: hostenv keeps only the declared keys (`MAS_*` except `MAS_SECRET_*`, and `mas.runtime.envkeys.DECLARED_KEYS`), drops every other host variable, an API key among them, and the process environment is scrubbed to the same allowlist. Other code reads `hostenv.get(name)` for a listed process-level key, and starts a child with `env=child_env(...)` (`child_env(..., lab=True)` for a lab or ctl child) from `mas.runtime.secrets`, never with the host environment. Run settings (every `MAS_LLM_*` key, the model, the skill and judge switches) are read once by the command line (`mas.ctl.env.install_run_settings`) into the job spec and read by code as `mas.runtime.settings.get(name)`, per job (a context variable), so two jobs in one process do not mix; hostenv has no overlay. A secret is a `{secret: NAME}` ref revealed into one child's `env`, never an overlay value. In tests, the `mas.testkit.hostenv` plugin (from the `mas-lab-testkit` package, loaded by pytest on its own) makes `monkeypatch.setenv` visible (a run key also lands in the default settings, in the ctl tests), binds the in-memory test secrets (mark a test `no_secrets` for an empty store) and puts the resolver and hostenv back as they were after each test.

Explicit options come first: the scheduler and cache path come from the job's run settings (`mas.runtime.settings`, read once from the environment by the CLI), live jobs of the controller carry the demo UI's choices in the run spec, and spawned run workers receive them in the job payload (`mas.lab.benchmark.host_overrides`).

`tests/test_no_host_reads_outside_ctl.py` fails when a module outside ctl and its short list of entry points uses `os.environ`, a spawn's `env` is not built by `child_env`, a YAML file is loaded bare, or a client sets a credential header by hand.
