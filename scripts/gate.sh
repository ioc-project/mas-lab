#!/usr/bin/env bash
# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
#
# One gate at a time, at a bounded width: run the checks a diff needs (scripts/gate_select.py) under a machine-wide
# lock, with at most 2 xdist workers (--dist worksteal) and, when /Volumes/MASRAM exists, temp files on the RAM disk.
#
#   scripts/gate.sh                 checks for the diff against origin/main (no coverage)
#   scripts/gate.sh --full          every job and every test, once, before handing a unit over
#   scripts/gate.sh --plan          print the steps and what is skipped, run nothing
#   scripts/gate.sh --lane NAME     name shown to a gate that waits for this one
#   scripts/gate.sh --python PATH   python of the venv with the packages (default: ./.venv, else python3)
#   other flags (--base REF, --workers N, --only STEP, --keep-going) go to gate_select.py
#
# The lock is a directory shared by every worktree of the machine, so two lanes never run two gates together; a
# waiting gate says who holds it. A holder that died is detected and its lock taken over. Developer tooling only.
set -u

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root" || exit 2
# shellcheck source=scripts/fast_env.sh
. "$root/scripts/fast_env.sh"

lane="$(basename "$root")"
python="$root/.venv/bin/python"
[ -x "$python" ] || python="python3"
plan_only=0
pass=()
while [ $# -gt 0 ]; do
  case "$1" in
    --lane) lane="$2"; shift 2 ;;
    --python) python="$2"; shift 2 ;;
    --plan) plan_only=1; shift ;;
    *) pass+=("$1"); shift ;;
  esac
done

if [ "$plan_only" = 1 ]; then
  exec "$python" scripts/gate_select.py --python "$python" ${pass[@]+"${pass[@]}"}
fi

lock=/tmp/mas-lab-gate.lock.d
acquire() {
  local waited=0
  until mkdir "$lock" 2>/dev/null; do
    holder="$(cat "$lock/owner" 2>/dev/null || true)"
    hpid="${holder%% *}"
    if [ -n "$hpid" ] && ! kill -0 "$hpid" 2>/dev/null; then
      echo "gate: lock held by a dead gate ($holder); taking it over" >&2
      rm -rf "$lock"
      continue
    fi
    if [ $((waited % 60)) = 0 ]; then
      echo "gate: waiting for the gate of ${holder#* } (pid $hpid), $waited s so far" >&2
    fi
    sleep 5
    waited=$((waited + 5))
  done
  echo "$$ $lane" >"$lock/owner"
}
release() { rm -rf "$lock"; }
acquire
trap release EXIT
trap 'exit 130' INT TERM

basetemp=""
if [ -n "${MAS_FAST_TMP-}" ]; then
  basetemp="$MAS_FAST_TMP/basetemp"
  rm -rf "$basetemp"
fi

started=$(date +%s)
"$python" scripts/gate_select.py --run --python "$python" ${basetemp:+--basetemp "$basetemp"} ${pass[@]+"${pass[@]}"}
code=$?
echo "gate: $(($(date +%s) - started)) s wall, lane $lane"
exit "$code"
