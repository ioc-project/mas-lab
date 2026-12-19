<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# agntcy-dir — an AGNTCY Directory, through the `agntcy-dir` Python client

| Field | Value |
|-------|--------|
| **ID** | `agntcy-dir` |
| **Type** | `agent_directory` |
| **URN** | `mas.agent_directory.agntcy_dir` |
| **Implementation** | `AgntcyDir` in `library_ioa.plugins.directory.agntcy_dir` |
| **Capabilities** | `search`, `publish`, `withdraw` |
| **Parameters** | `server_address`, `auth_mode`, `auth_token`, `spiffe_socket_path`, `jwt_audience`, `tls_ca_file`, `tls_cert_file`, `tls_key_file`, `tls_server_name`, `tls_skip_verify`, `spiffe_svid_timeout_s`, `timeout_s`, `limit` |

This plugin finds, publishes and withdraws agent records in an AGNTCY Directory. It uses the official Python client,
`agntcy-dir`, which is an optional dependency: install `mas-lab-library-ioa[directory]`. Without it, a call is refused
with a message that says so. The client's generated packages come from the buf.build Python index, not PyPI, so add
`--extra-index-url https://buf.build/gen/python` to the install.

- `search(query)` asks the Directory for the record ids that match (`SearchCIDs`) and pulls those records. `query` may
  hold `name`, `version`, `author`, `skill` and `domain` (a skill or domain *name*, such as
  `natural_language_processing/text_completion`). All the fields given must match. A value is exact, unless it holds
  `*`, `?` or `[...]`, which the Directory reads as a glob. Each result is the OASF record with its `id` (the record's
  content id) and, when the record has them, an `a2a` mapping with the agent's `url` and `card`. A search returns at
  most `limit` records.
- `publish(record)` pushes the record to the Directory's store and returns its id. The Directory validates the record.
  It does not announce the record on the routing network.
- `withdraw(id)` deletes the record from the store. A record that is already gone is not an error.

Every call has a deadline of `timeout_s`. The client's own methods take none, so the plugin calls its gRPC stubs with
one. The plugin reads no environment: every setting is a parameter. `auth_token` is a secret reference, revealed when the
first call builds the client. An error names the call and the gRPC status (`unavailable`, `permission denied`,
`timed out`), never the text the Directory sent.

Defaults, when a parameter is not given: `server_address` `127.0.0.1:8888`; `auth_mode` empty (a plaintext channel, for a
local Directory only); `tls_skip_verify` false; `spiffe_svid_timeout_s` 30; `timeout_s` 30; `limit` 100; every other
string empty. `auth_mode` `oidc` needs `auth_token`; `tls` needs the CA, certificate and key files; `x509` needs
`spiffe_socket_path`; `jwt` needs `spiffe_socket_path` and `jwt_audience`.

```yaml
apiVersion: infra/v1
kind: LifecycleHook
metadata: {name: directory}
spec:
  hooks:
    - id: register
      plugin: directory-register
      params:
        directory:
          server_address: dir.example.org:443
          auth_mode: oidc
          auth_token: {secret: directory-token}
        authors: [team@example.org]
        skills: [{name: natural_language_processing/text_completion, id: 10201}]
```

## Compatibility

- **Origin:** the AGNTCY Directory (`github.com/agntcy/dir`), through its official Python client `agntcy-dir`
  (`agntcy.dir_sdk.client`: `Client`, `Config`), and the message types it ships (`core_v1`, `search_v1`).
- **Pinned version:** `agntcy-dir>=1.9,<2` (the `directory` extra). The code was read against `agntcy-dir` 1.9.3. The
  client's generated dependencies are published on the buf.build Python index (`https://buf.build/gen/python`), so an
  install needs `--extra-index-url https://buf.build/gen/python`.
- **Wrapped or reimplemented:** wrapped. The client builds the channel and the authentication; this plugin builds the
  requests, calls the stubs with a deadline and reads the answers. No record format or protocol is reimplemented.
- **Conformance run:** none that we know of from AGNTCY. The tests run the `agent_directory` kit on a directory in
  memory, and check the requests built here against the real `agntcy-dir` message types when the client is installed.
- **Not verified:** any call against a real Directory server; that every auth mode connects; the exact status the
  Directory answers for a missing record on delete (the plugin treats `NOT_FOUND` as already gone); that a glob value
  is read as a glob by every Directory version.
