<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# ed25519-seed — generate an Ed25519 key seed

| Field | Value |
|-------|--------|
| **ID** | `ed25519-seed` |
| **Type** | `secret_generator` |
| **URN** | `mas.secret_generator.ed25519-seed` |
| **Implementation** | `Ed25519SeedGenerator` in `mas.library.standard.plugins.secrets.generators` |
| **Parameters** | none (`PARAMS_SCHEMA` refuses any) |

32 random bytes, base64: the form an identity scheme's `key` reads as an Ed25519 key. Only `mas-ctl` runs it, when it writes the file store. See [Secrets](../../../../../../../docs/references/secrets.md).
