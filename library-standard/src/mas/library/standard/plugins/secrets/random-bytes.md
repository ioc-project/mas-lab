<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# random-bytes — generate random bytes

| Field | Value |
|-------|--------|
| **ID** | `random-bytes` |
| **Type** | `secret_generator` |
| **URN** | `mas.secret_generator.random-bytes` |
| **Implementation** | `RandomBytesGenerator` in `mas.library.standard.plugins.secrets.generators` |
| **Parameters** | `bytes` (required, whole number, 1 to 524288), `encoding` (required, `base64` or `hex`) |

`bytes` random bytes, written as text in `encoding`. There is no default for either parameter. The size cap keeps the text, `hex` included, within the file store's size cap. The parameters are declared in `PARAMS_SCHEMA` and checked by `mas-ctl`. Only `mas-ctl` runs it, when it writes the file store. See [Secrets](../../../../../../../docs/references/secrets.md).
