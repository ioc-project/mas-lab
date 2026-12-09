# Release checks

Rules that keep a first run working, and the test that enforces each one. A change that breaks a rule fails CI.

| Rule | Test |
| --- | --- |
| The documented first run works as written: install, store a key, run an agent, run a benchmark. | `tests/tutorials/test_first_run_regressions.py` |
| Every `mas-lab` and `mas-ctl` command in a fenced shell block of the docs exists, and each long flag on its lines is an option of that command (or of the nearest existing parent command). | `tests/test_docs_commands_exist.py` |
| The docs install the latest release. They never pin a version or a commit. The check matches `pip install mas-...==`, `git checkout|reset --hard <sha>` and `mas-lab@<sha>` only. | `tests/test_docs_commands_exist.py::test_install_docs_never_pin_a_version_or_commit` |
| Every package's wheel holds every file git tracks under its `src/` (needs `uv`; skipped without it), and every package is in the publish list. | `tests/test_wheel_contents.py` |
| `--dry-run` runs the same checks as a real run and prints the least number of model calls. | `tests/tutorials/test_first_run_regressions.py` |
| A run where every delegation fails exits with an error. | `tests/tutorials/test_first_run_regressions.py` |
| A live `benchmark run` at a terminal asks before more than 500 executions, counted from the run's own options (`--yes` skips the question). The sample lab (1250 executions) asks. | `tests/tutorials/test_first_run_regressions.py` |
| The host a leaf sends its requests to is logged (shown with `-v`; the line is at INFO). | `tests/tutorials/test_first_run_regressions.py` |
| Nothing a lab run writes holds a host path or user name: the run output folder, the trace cache, the pipeline step caches, the `last-run.json` pointer, the controller log, and an exported bundle (files, links, manifest, owner names). A path is relative to the file that holds it (`trace_path` in `results.csv` is read with `mas.lab.paths.read_results_rows`), `~/...` under the home folder, else `name#hash`. | `tests/tutorials/test_run_files_portable.py` |
| The skill tools put no host path in the text a model sees, for the native, LangChain and ADK backends: `activate_skill`, `list_skill_files`, `read_skill_file`, `run_skill_script` results and their error text (a system error gives its reason only). A skill is addressed by name and relative file; a one-off `command` argument that is a listed skill file is resolved before it runs. Not guaranteed: what a script or command prints (stdout, stderr), which is its author's output. | `library-skills/tests/test_skill_tools.py::test_prompt_and_results_hold_no_host_path_and_the_script_still_runs`, `::test_backend_errors_reach_the_model_without_the_host_path` |

### Guards for behaviour that was already correct

These tests came with the first-run review but cover code this change did not alter. They keep the behaviour from regressing; they are not fixes.

- A gateway row without its own key never receives the `openai` key.
- The `standard:llm-proxy` infra ref does not collide with the default bundle.
- `docker/.env.example` holds no credential.
- Tutorial Python blocks call only methods `A2AClient` has.

## Adding a tutorial or a doc

- Show a command only if it runs. The docs test reads every fenced `bash` block.
- Say how big a run is before the command that starts it (agents, items, repeats, executions).
- Never write a version or a commit in an install line.
