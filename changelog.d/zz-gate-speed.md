<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
- Developer tooling: `scripts/gate.sh` runs one gate at a time (a machine-wide lock, at most 2 xdist workers with `--dist worksteal`, temp files on `/Volumes/MASRAM` when it exists) and picks the checks a diff needs from the CI selectors; every test has a 300 s ceiling (`timeout` in the pytest settings); `task certify-all` runs two kinds at once and prints the seconds of each kind, hashes the kernel and the kit once per kind in a run and starts the two hash-seed children of a design pattern together; changelog entries are fragments in `changelog.d/` folded by `scripts/changelog_merge.py`, so lanes stop conflicting on `CHANGELOG.md`.
