<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# directory-register — list each served agent in an agent directory

| Field | Value |
|-------|--------|
| **ID** | `directory-register` |
| **Type** | `lifecycle_hook` |
| **URN** | `mas.lifecycle_hook.directory-register` |
| **Implementation** | `DirectoryRegisterHook` in `library_ioa.plugins.directory.register` |
| **Events** | `agent.opened`, `agent.closed` |
| **Parameters** | `plugin`, `directory`, `prefix`, `authors`, `skills`, `domains`, `dry_run` |

On `agent.opened` the hook builds an OASF 1.1.0 record for the agent: its name (`prefix` plus the agent id), the MAS
version and description, the A2A url as a locator and the served agent card as an `integration/a2a` module. `authors`,
`skills` and `domains` come from the row; taxonomy is never guessed from names. It then searches the directory for
the records with the same name, version and author (what a run that was killed left), withdraws those that match
exactly, publishes the new one and keeps its id in memory. On `agent.closed` it withdraws that record. An agent with no A2A url is not listed. There is no state file.

`plugin` names the `agent_directory` plugin (`agntcy-dir`), `directory` its parameters (a secret is a reference). The
hook does not check the record: the Directory validates it against the OASF schema when it is pushed. `mas-ctl
validate` checks that the MAS has a version and that `directory` fits the plugin's schema. With `dry_run: true` the
hook builds and logs the record and calls nothing. Use `on_error: fail` to stop a start that is not listed.

See `agntcy-dir` for a full row.

## Compatibility

- **Origin:** the record is an OASF 1.1.0 record (`github.com/agntcy/oasf`), the one the AGNTCY Directory stores.
- **Pinned version:** OASF `1.1.0` (`schema_version`); the A2A card schema `v0.3.0` for `card_data`.
- **Wrapped or reimplemented:** the record is built here as plain data (name, version, authors, skills, domains,
  locator, A2A module); the Directory calls are the `agntcy-dir` plugin, which wraps the `agntcy-dir` Python client.
- **Conformance run:** none against the OASF schema server. The tests run the lifecycle hook kit and the hook against a
  directory in memory.
- **Not verified:** that a real Directory accepts these records (taxonomy ids and the embedded card are the caller's
  and the exposure's); any call against a real Directory.
