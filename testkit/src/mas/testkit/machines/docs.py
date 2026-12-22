#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tables of the design documents, written from the machine specs, so a document cannot drift from the machine.

A document holds a block between two marks::

    <!-- machine-table: activation -->
    ...the table, written by this module...
    <!-- /machine-table -->

and the layers of the machines (derived from their syncs, written nowhere) between ``machine-layers: host`` and
``/machine-layers`` in the same way.

``python -m mas.testkit.machines.docs --write`` rewrites each block from the spec of the machine it names and
``--check`` (the default) fails when a block differs from what the spec says. The kit test does the same.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from mas.runtime.machines.spec import Machine, load
from mas.testkit.machines import spec as written

BLOCK = re.compile(r"(<!-- machine-table: (\w+) -->\n)(.*?)(<!-- /machine-table -->)", re.S)
LAYERS = re.compile(r"(<!-- machine-layers: (\w+) -->\n)(.*?)(<!-- /machine-layers -->)", re.S)
FILES = (
    "design/activation-state.md",
    "design/timer-events.md",
    "references/trust.md",
    "references/kernel-invariants.md",
)


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _guard(rule_guard: str) -> str:
    return "always" if rule_guard == "True" else f"`{_cell(rule_guard)}`"


def table(machine: Machine) -> str:
    """One row for each rule, in the order of the spec: the input, when it applies, what changes, what is said."""
    lines = [
        f"The table of `{machine.name}`, written from `mas/runtime/machines/specs/{machine.name}.yaml`"
        " (do not edit it here: change the spec and run `python -m mas.testkit.machines.docs --write`).",
        "",
        "| Input | When | Next state | Output | Answers |",
        "|---|---|---|---|---|",
    ]
    for r in machine.rules:
        nxt = ", ".join(f"`{v}` = `{_cell(e)}`" for v, e in r.set.items()) if r.accepted else "unchanged (refused)"
        nxt = nxt or "unchanged"
        cites = ", ".join(f"`{c}`" for c in machine.cites(r))
        lines.append(f"| `{r.input}` | {_guard(r.guard)} | {nxt} | `{_cell(r.out)}` | {cites} |")
    lines.append("")
    return "\n".join(lines)


def layers(coupling_name: str) -> str:
    """The machines of a coupling by layer, the highest first, each with the machines it needs."""
    from mas.runtime.machines.coupling import load_coupling

    coupling = load_coupling(coupling_name)
    tables = coupling.tables()
    rank = coupling.layers(tables)
    needs_of = coupling.needs(tables)
    lines = [
        f"The layers of the machines of `{coupling_name}`, derived from the syncs the machines join (do not edit it"
        " here: change a link in a spec and run `python -m mas.testkit.machines.docs --write`). A machine stands one"
        " layer above the highest machine it needs.",
        "",
        "| Layer | Machine | Needs |",
        "|---|---|---|",
    ]
    for name in sorted(rank, key=lambda n: (-rank[n], n)):
        needs = ", ".join(f"`{n}`" for n in needs_of[name]) or "nothing"
        lines.append(f"| {rank[name]} | `{name}` | {needs} |")
    lines.append("")
    return "\n".join(lines)


def render(text: str) -> str:
    """The document with each marked block rewritten from its spec."""
    text = BLOCK.sub(lambda m: f"{m.group(1)}{table(load(m.group(2)))}{m.group(4)}", text)
    return LAYERS.sub(lambda m: f"{m.group(1)}{layers(m.group(2))}{m.group(4)}", text)


def problems(docs: Path | None = None) -> list[str]:
    docs = docs or written.docs_dir()
    if docs is None:
        return []
    out = []
    for name in FILES:
        text = (docs / name).read_text(encoding="utf-8")
        if not (BLOCK.search(text) or LAYERS.search(text)):
            out.append(f"{name} has no machine-table block")
        elif render(text) != text:
            out.append(f"{name}: a table differs from its spec; run `python -m mas.testkit.machines.docs --write`")
    return out


def main(argv: list[str]) -> int:
    docs = written.docs_dir()
    if docs is None:
        print("no docs/ next to the code")
        return 1
    if "--write" in argv:
        for name in FILES:
            path = docs / name
            path.write_text(render(path.read_text(encoding="utf-8")), encoding="utf-8")
        return 0
    bad = problems(docs)
    for line in bad:
        print(line)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
