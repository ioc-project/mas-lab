#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where the runtime touches the world, held to a list (checked offline).

A machine (a table, a store, the kernel, the loop that runs them) must give the same answer to the same message on any
host and on any day, so a recorded run replays and another implementation can be held to it. That is lost the moment a
step reads a clock, draws a random number, reads the environment, opens a file or waits. So each module of the runtime
is scanned for the primitives that do, in seven families:

- ``net``: sockets and HTTP clients;  ``proc``: processes and threads;  ``time``: a clock or a sleep;
- ``rand``: random numbers and fresh ids;  ``fs``: files;  ``env``: the environment;  ``await``: a suspension.

``catalog/io_allowlist.yaml`` (kept in ``runtime/tests``) says which module may use which family. A module that uses one
it is not listed for fails, and so does a list entry nobody uses any more (the list only shrinks by itself). The
*zone* is the part that decides (``kernel``, ``machines``, ``schema``, the loop of the driver): a module there is listed
only with a reason, and no executor is in it.

``python -m mas.testkit.machines.determinism --write`` rewrites the allowed families from what the scan finds, keeping
the reasons; the review of the list is the review of the change.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import yaml

FAMILIES = {
    "net": {"socket", "ssl", "http.client", "urllib.request", "requests", "httpx", "aiohttp", "websockets"},
    "proc": {"subprocess", "multiprocessing", "threading", "concurrent.futures"},
    "time": {"time"},
    "rand": {"random", "secrets", "uuid"},
    "fs": {"tempfile", "shutil", "sqlite3", "glob"},
}
CLOCK_CALLS = {"now", "utcnow", "today", "sleep"}
FILE_CALLS = {"read_text", "write_text", "read_bytes", "write_bytes", "mkdir", "unlink", "iterdir", "rglob", "touch"}
ENV_NAMES = {"environ", "getenv"}
ZONE = ("kernel/", "machines/", "schema/", "driver/loop.py")
PACKAGE = Path(__file__).resolve().parents[5] / "runtime" / "src" / "mas" / "runtime"
LIST = Path(__file__).resolve().parents[5] / "runtime" / "tests" / "io_allowlist.yaml"


def _module_family(name: str) -> str | None:
    for family, names in FAMILIES.items():
        if any(name == n or name.startswith(n + ".") for n in names):
            return family
    return None


def families_of(source: str) -> set[str]:
    """The families of primitives a module uses."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {f for a in node.names if (f := _module_family(a.name))}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if f := _module_family(node.module):
                found.add(f)
            if node.module == "os" and any(a.name in ENV_NAMES for a in node.names):
                found.add("env")
        elif isinstance(node, ast.Await | ast.AsyncFor | ast.AsyncWith):
            found.add("await")
        elif isinstance(node, ast.Attribute):
            if node.attr in ENV_NAMES and isinstance(node.value, ast.Name) and node.value.id == "os":
                found.add("env")
            elif node.attr in CLOCK_CALLS | {"perf_counter", "monotonic"}:
                found.add("time")
            elif node.attr in FILE_CALLS:
                found.add("fs")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            found.add("fs")
    return found


def scan(root: Path = PACKAGE) -> dict[str, list[str]]:
    """``{module path under the package: sorted families}`` for every module that uses a primitive."""
    out = {}
    for path in sorted(root.rglob("*.py")):
        got = families_of(path.read_text(encoding="utf-8"))
        if got:
            out[path.relative_to(root).as_posix()] = sorted(got)
    return out


def in_zone(path: str) -> bool:
    return path.startswith(ZONE)


def problems(found: dict[str, list[str]] | None = None, data: dict | None = None) -> list[str]:
    """What the scan finds against the list: a use nobody listed, a listing nobody uses, a zone module without a
    reason."""
    found = scan() if found is None else found
    data = yaml.safe_load(LIST.read_text(encoding="utf-8")) if data is None else data
    allowed, reasons = data.get("allowed") or {}, data.get("zone_reasons") or {}
    out = []
    for path in sorted(set(found) | set(allowed)):
        have, may = set(found.get(path, ())), set(allowed.get(path, ()))
        if have - may:
            out.append(f"{path} uses {sorted(have - may)}, which the list does not allow: an effect is an executor's")
        if may - have:
            out.append(f"{path} is listed for {sorted(may - have)} and does not use it: take it off the list")
        if allowed.get(path) and in_zone(path) and path not in reasons:
            out.append(f"{path} decides, and is listed for {sorted(may)} with no reason in zone_reasons")
    out += [f"zone_reasons names {p}, which is not listed" for p in reasons if p not in allowed]
    return out


def write() -> None:
    """Rewrite the allowed families from the scan; the reasons stay."""
    old = yaml.safe_load(LIST.read_text(encoding="utf-8")) if LIST.exists() else {}
    found = scan()
    head = LIST.read_text(encoding="utf-8").split("\nallowed:")[0] + "\n" if LIST.exists() else ""
    lines = ["allowed:", *(f"  {p}: [{', '.join(f)}]" for p, f in found.items()), "zone_reasons:"]
    lines += [f"  {p}: {json.dumps(r)}" for p, r in sorted((old.get("zone_reasons") or {}).items()) if p in found]
    LIST.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--write" in sys.argv:
        write()
    else:
        found = problems()
        print("\n".join(found) or "the runtime touches the world only where the list says")
        sys.exit(1 if found else 0)
