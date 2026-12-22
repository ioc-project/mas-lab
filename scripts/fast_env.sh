# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
#
# Developer tooling only (no product setting reads these): when the RAM disk /Volumes/MASRAM exists, move the
# churn of a test run onto it (temporary directories, bytecode, ruff and pytest caches). Without the disk this file
# sets nothing. Sourced by .envrc and by scripts/gate.sh; `task` computes the same values in Taskfile.yml.
#
# Several gates must not share a basetemp: scripts/gate.sh runs one gate at a time and passes --basetemp itself.

if [ -d /Volumes/MASRAM ] && [ -w /Volumes/MASRAM ]; then
  MAS_FAST_TMP=/Volumes/MASRAM/mas
  if mkdir -p "$MAS_FAST_TMP/tmp" "$MAS_FAST_TMP/pycache" "$MAS_FAST_TMP/ruff" "$MAS_FAST_TMP/pytest_cache" 2>/dev/null; then
    export MAS_FAST_TMP
    export TMPDIR="$MAS_FAST_TMP/tmp"
    export PYTHONPYCACHEPREFIX="$MAS_FAST_TMP/pycache"
    export RUFF_CACHE_DIR="$MAS_FAST_TMP/ruff"
    case " ${PYTEST_ADDOPTS-} " in
      *" cache_dir="*) ;;
      *) export PYTEST_ADDOPTS="${PYTEST_ADDOPTS:+$PYTEST_ADDOPTS }-o cache_dir=$MAS_FAST_TMP/pytest_cache" ;;
    esac
  else
    unset MAS_FAST_TMP
  fi
fi
