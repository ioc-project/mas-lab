<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Changelog fragments

A lane does not edit `CHANGELOG.md`. It adds one file here, `changelog.d/<lane>-<slug>.md`, holding one entry: a single
line that starts with `- `, in the style of the entries under `## Unreleased`.

`python3 scripts/changelog_merge.py` puts the fragments at the top of `## Unreleased`, in file-name order, and deletes
them. Run it when the notes are cut or at the last merge, not in a lane. `--check` validates the fragments and
`--dry-run` prints the result.
