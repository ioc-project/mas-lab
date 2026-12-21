<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->

# MAS Lab

MAS Lab builds, runs, and tests multi-agent systems (MAS) from YAML files. A MAS
is a team of LLM agents with tools and a workflow that says who talks to whom.

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)](docs/python-support.md)

It is for three audiences:

- **Developers** write agents, tools, and workflows as specs instead of glue code. Start with the [tutorials](docs/tutorials/index.md).
- **Enterprises** add policy, audit, and budget controls as overlays. Start with the [user guide](docs/user-guide.md).
- **Researchers** run repeatable experiments and compare designs. Start with the [paper labs](docs/paper/index.md).

Links:

- **Documentation site:** [ioc-project.github.io/mas-lab](https://ioc-project.github.io/mas-lab/)
- **Release process:** [RELEASE-PROCESS.md](RELEASE-PROCESS.md)
- **Release notes:** [v0.1 post](docs/blog/posts/2026-06-17-v0-1-release/index.md) · [v0.2 post](docs/blog/posts/2026-09-30-v0-2-release/index.md)

## What MAS Lab provides

Prototype multi-agent demos are easy. Trusting them in production is not,
because prompts, tools, orchestration, and control are interwoven. Behaviour is
then hard to reproduce, debug, or govern.

MAS Lab separates intent, execution, observability, and governance through one
specification. It provides:

- Declarative specs for agents, tools, workflows, and contracts.
- Runtime enforcement of those contracts at system boundaries.
- Governance and experiment overlays (small YAML files merged onto a spec).
- Tracing, replay, and benchmark pipelines.
- Three reproducible [paper labs](docs/paper/index.md) (Section 5 of the article).

## Get started

<!-- TEMPORARY: remove this note after the first successful public PyPI upload. -->
> **PyPI publication pending:** the package names and installation path are
> prepared, but the public packages are not uploaded yet. Use the Docker or
> developer workspace paths below until the first PyPI release is complete.

```bash
# 1 — Install the packages (once published; until then see the paths below)
uv venv
uv pip install mas-lab
export PATH="$PWD/.venv/bin:$PATH"

# 2 — Configure LLM access (interactive, writes ~/.config/mas/config.yaml)
mas-lab init

# 3 — Store the API key (never in YAML)
echo KEY | mas-ctl secrets set openai

# 4 — Run the trip-planner sample
#    (`samples:` resolves the app shipped in library-samples/; from a source
#    checkout you can pass library-samples/apps/trip-planner/mas.yaml instead)
mas-ctl run-mas samples:apps/trip-planner/mas.yaml \
  --infra-ref standard:openai \
  --run-dir "$PWD/runs/trip-planner" \
  -q "Plan a trip from Celestia to Verdantia"

# 5 — Inspect the trace written by step 4
mas-lab telemetry show runs/trip-planner/traces/events.jsonl
mas-lab plot trajectory runs/trip-planner/traces/events.jsonl \
  --format html -o traces/trip-planner-trajectory.html
```

Step 4 writes `runs/trip-planner/traces/events.jsonl`, the machine-readable trace of the
run (one JSON event per line). Step 5 prints it and plots the trajectory.

Pick the installation mode that matches your job:

| Mode | Use it for | Validation entry point |
| --- | --- | --- |
| **PyPI + uv venv** (once published) | Running a published release | `mas-ctl validate` / `mas-ctl chat` |
| **Docker** | Running without a local Python environment | `docker compose --profile tools run --rm cli mas-ctl validate ...` |
| **Developer workspace** | Editing MAS Lab itself | `uv run pytest`, `task verify-lint`, or `task verify-unit` |

Full install steps: [Tutorial 0 — Environment setup](docs/tutorials/00-environment-setup/README.md).
The documentation site mirrors [`docs/`](docs/); start at [docs/index.md](docs/index.md).

Then continue with:

| Path              | Link                                                         |
| ----------------- | ------------------------------------------------------------ |
| CLI (`mas-lab`)   | [docs/cli/mas-lab.md](docs/cli/mas-lab.md)                   |
| CLI (`mas-ctl`)   | [docs/cli/mas-ctl.md](docs/cli/mas-ctl.md)                   |
| Tutorials         | [docs/tutorials/](docs/tutorials/index.md)                   |
| Web UI (authoring)| [docs/ui/index.md](docs/ui/index.md)                         |
| Live dashboard    | [docs/ui/live.md](docs/ui/live.md)                           |
| Paper labs        | [docs/paper/index.md](docs/paper/index.md)                   |
| Labs vs libraries | [docs/labs-and-libraries.md](docs/labs-and-libraries.md)     |

## Protocols are adapters, not core logic

MCP (Model Context Protocol, for remote tools) and A2A (Agent2Agent, for remote
agents) are deployment concerns. You do not need them to test an agent's
reasoning or workflow.

Build and test an agent with local tools and local delegation first. When you
need a remote tool server or a remote peer, MAS Lab swaps in an infra adapter.
The agent logic does not change.

Keeping protocols in the infra layer has these effects:

- Agent logic stays stable while transport and protocol choices change.
- You certify protocol behaviour once and reuse it across agents.
- Protocol upgrades and compliance fixes land in one place, not in every agent.
- Minimal agents carry no remote-protocol code.
- Security review and auditing happen at the integration boundary.

Details:

- [Tutorial 4](docs/tutorials/04-mcp-tools/README.md) switches local tool execution to MCP.
- [Tutorial 5](docs/tutorials/05-a2a-agents/README.md) switches a delegated agent from local to A2A.
- [MCP infra reference](docs/references/tool-server-registry.md)
- [A2A](docs/standards/a2a.md) · [A2A internals](docs/a2a/developer.md)
- [Infra manifest model](docs/manifests/infra.md)

## Packages

| Directory | Role |
| --------- | ---- |
| `runtime/` | Runtime package (the kernel of the harness) — contracts, plugins, design patterns |
| `ctl/` | Orchestration — `chat`, `run-mas`, `validate` ([flags](docs/cli/mas-ctl.md)) |
| `.` (repo root) | Meta-package — installs the runtime package, control plane, lab components, and libraries |
| `lab/components/core/` | Lab CLI (`mas-lab`) plus contracts, telemetry, and shared utilities |
| `library-standard/` | Flavours, overlays, infra bundles |

`mas-lab` is an empty meta-package. The `mas-lab` command ships in
`lab/components/core/`. Installing the meta-package pulls core, bench, controller,
runtime, ctl, and the published libraries. The lab itself is the three
components under `lab/components/`. Wheel names are generated into the
[packages reference](docs/packages-reference.md).

A **lab** (`*.lab/` plus `lab-config.yaml`) is where you run experiments. A
**library** is a folder with `library.yaml` holding reusable apps, tools, and
plugins. See [labs and libraries](docs/labs-and-libraries.md) for when to create
each and how `name:path` references work. Developers: see the
[library discovery contract](docs/library-discovery.md).

The [package map](docs/libraries.md) lists installable packages. The
[packages reference](docs/packages-reference.md) is auto-generated and lists
dependencies and extras.

## Supported versions

Security fixes are applied to the latest release on the `main` branch.

| Version               | Supported   |
| --------------------- | ----------- |
| latest on `main`      | yes         |
| older tagged releases | best effort |

### Python versions

| Python | Support | Tested |
| ------ | ------- | ------ |
| 3.11, 3.12, 3.13, 3.14 | full | 3.14 on every pull request and push; 3.11 on every push to `main`; every version weekly and before a release |
| 3.14t (free-threaded) | partial | weekly and before a release, for the components that install on it |

[Python version support](docs/python-support.md) says how and when each version is tested, which
components do not yet support the free-threaded build, and why.

## Citing this work

If you use MAS Lab in research or publications, cite the
[MAS Lab article](https://arxiv.org/abs/2606.30546)
([arXiv:2606.30546](https://arxiv.org/abs/2606.30546)) — not only this
repository. Reproduction of Section 5 is on the
[Paper](docs/paper/index.md) page.

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and
[SECURITY.md](SECURITY.md).

## License

Distributed under the `Apache 2.0` License. See [LICENSE](LICENSE) for more
information. Third-party catalog facts from [models.dev](https://models.dev)
(MIT) are listed in [NOTICE](NOTICE).
