#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The tables of the design documents, written from the machine specs, so a document cannot drift from the machine.

A document holds a block between two marks::

    <!-- machine-table: activation -->
    ...the table, written by this module...
    <!-- /machine-table -->

the layers of the machines (derived from their syncs, written nowhere) between ``machine-layers: host`` and
``/machine-layers`` in the same way, and the catalog of the wire (every command and answer of the seam, from the models
of ``schema/``) and the table of executors (from the registry of ``driver/executors``) between ``wire-catalog`` and
``executor-table`` marks (and the catalog of the machines with commands, from ``machines/catalog.py``, between
``machine-catalog`` marks). Three more blocks come from the code and the contract catalogue: the kinds of contract the
kit has (``contract-kinds``, from ``mas.testkit.catalog``), the groups of APIs a plugin may declare (``api-groups``,
from ``mas.runtime.contracts.apis.GROUPS``) and the contracts of the kernel (``contract-table``, the interface and the
resource of each kind).

``python -m mas.testkit.machines.docs --write`` rewrites each block from the spec of the machine it names and
``--check`` (the default) fails when a block differs from what the spec says. The kit test does the same.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path

from mas.runtime.machines.spec import Machine, load
from mas.testkit.machines import spec as written

BLOCK = re.compile(r"(<!-- machine-table: (\w+) -->\n)(.*?)(<!-- /machine-table -->)", re.S)
LAYERS = re.compile(r"(<!-- machine-layers: (\w+) -->\n)(.*?)(<!-- /machine-layers -->)", re.S)
WIRE = re.compile(r"(<!-- wire-catalog -->\n)(.*?)(<!-- /wire-catalog -->)", re.S)
EXECUTORS = re.compile(r"(<!-- executor-table -->\n)(.*?)(<!-- /executor-table -->)", re.S)
CATALOG = re.compile(r"(<!-- machine-catalog -->\n)(.*?)(<!-- /machine-catalog -->)", re.S)
CONTRACT_KINDS = re.compile(r"(<!-- contract-kinds -->\n)(.*?)(<!-- /contract-kinds -->)", re.S)
API_GROUPS = re.compile(r"(<!-- api-groups -->\n)(.*?)(<!-- /api-groups -->)", re.S)
CONTRACT_TABLE = re.compile(r"(<!-- contract-table -->\n)(.*?)(<!-- /contract-table -->)", re.S)
FILES = (
    "references/verify.md",
    "references/plugin-apis.md",
    "references/contracts.md",
    "design/activation-state.md",
    "design/timer-events.md",
    "references/trust.md",
    "references/kernel-invariants.md",
    "references/executors.md",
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


def _type(prop: dict) -> str:
    if "enum" in prop:
        return "|".join(str(v) for v in prop["enum"])
    if "const" in prop:
        return str(prop["const"])
    if "anyOf" in prop:
        return " or ".join(_type(p) for p in prop["anyOf"])
    if "$ref" in prop:
        return prop["$ref"].rsplit("/", 1)[-1]
    kind = prop.get("type", "any")
    return f"list of {_type(prop.get('items', {}))}" if kind == "array" else str(kind)


def _fields(schema: dict) -> str:
    required = set(schema.get("required", ()))
    return ", ".join(
        f"`{n}`{'' if n in required else '?'}: {_cell(_type(p))}"
        for n, p in schema.get("properties", {}).items()
        if n != "kind"
    )


def wire() -> str:
    """Every command and answer of the seam, with its fields (generated from the models) and who serves or gives it."""
    from mas.runtime.driver.executors import EXECUTORS as executors
    from mas.runtime.driver.executors import TABLE
    from mas.runtime.machines import wire as w

    schemas = {
        "command": {n: c.model_json_schema() for n, c in w.COMMANDS.items()},
        "answer": {n: c.model_json_schema() for n, c in w.ANSWERS.items()},
    }
    lines = [
        "The commands of the kernel, by kind, and the executor that serves each (a field marked `?` has a default). "
        "Written from `mas/runtime/schema/egress.py` (do not edit it here: change the model and run "
        "`python -m mas.testkit.machines.docs --write`).",
        "",
        "| Command | Served by | Fields |",
        "|---|---|---|",
    ]
    for kind in w.command_kinds():
        name = kind.partition(".")[0]
        ex = TABLE.get(kind)
        lines.append(
            f"| `{kind}` | {f'`{ex.name}`' if ex else 'nobody (asks nothing)'} | {_fields(schemas['command'][name])} |"
        )
    lines += [
        "",
        "The answers, and the executors that may give each:",
        "",
        "| Answer | Given by | Fields |",
        "|---|---|---|",
    ]
    for name, schema in schemas["answer"].items():
        by = ", ".join(f"`{e.name}`" for e in executors if w.ANSWERS[name] in e.answers) or "the outside of the driver"
        lines.append(f"| `{name}` | {by} | {_fields(schema)} |")
    lines.append("")
    return "\n".join(lines)


def executors() -> str:
    """The executors and the observers of the driver, from the registry."""
    from mas.runtime.driver.executors import EXECUTORS as registry
    from mas.runtime.driver.executors import TAPS

    lines = [
        "The executors the loop runs, written from `mas/runtime/driver/executors` (do not edit it here).",
        "",
        "| Executor | Serves | Answers | Runs | Module |",
        "|---|---|---|---|---|",
    ]
    for ex in registry:
        answers = ", ".join(f"`{a.__name__}`" for a in ex.answers) or "none"
        kinds = ", ".join(f"`{k}`" for k in ex.serves)
        lines.append(
            f"| `{ex.name}` | {kinds} | {answers} "
            f"| {'with the others of its step' if ex.deferred else 'one command at a time'} "
            f"| `{type(ex).__module__.removeprefix('mas.runtime.driver.')}` |"
        )
    lines += [
        "",
        "The observers, in the order they run before and after each step:",
        "",
        "| Observer | Module |",
        "|---|---|",
    ]
    lines += [
        f"| `{t.name}` | `{type(t).__module__.removeprefix('mas.runtime.driver.')}.{type(t).__name__}` |" for t in TAPS
    ]
    lines.append("")
    return "\n".join(lines)


def _ids(ids: list[str]) -> str:
    """``12 (AD-01 to AD-12)``: how many invariants, and the first and last."""
    return f"{len(ids)} ({ids[0]} to {ids[-1]})" if len(ids) > 1 else (f"1 ({ids[0]})" if ids else "0")


def contract_kinds() -> str:
    """One row for each kind of the contract catalogue: its invariants, the properties they check and the gaps."""
    from mas.testkit import catalog

    lines = [
        "| Kind | Invariants | Properties checked | Gaps | What it protects |",
        "|---|---|---|---|---|",
    ]
    for kind, entry in sorted(catalog.kinds().items()):
        props = entry["properties"]
        gaps = sum(1 for p in props if p.get("gap"))
        lines.append(
            f"| `{kind}` | {_ids(list(catalog.invariants_of(kind)))} | {len(props) - gaps} | {gaps} "
            f"| {_cell(entry['resource'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def api_groups() -> str:
    """The groups of APIs of ``contracts/apis.py``: each one's APIs, machine inputs and declaring kinds."""
    from mas.runtime.contracts.apis import GROUPS

    lines = [
        "| Group | APIs | Drives (machine input) | Kinds that may declare it |",
        "|---|---|---|---|",
    ]
    for group, apis in GROUPS.items():
        drives = list(dict.fromkeys(d for a in apis.values() for d in a.drives if d != "-"))
        kinds = sorted({k for a in apis.values() for k in a.kinds})
        names = ", ".join(f"`{n}`" for n in apis)
        inputs = ", ".join(f"`{d}`" for d in drives) or "no machine input (a guard checks it)"
        lines.append(f"| `{group}` | {names} | {inputs} | {', '.join(f'`{k}`' for k in kinds)} |")
    lines.append("")
    return "\n".join(lines)


def contract_table() -> str:
    """The interface of each kind of the catalogue (the class the kernel calls) and the resource it protects."""
    from mas.testkit import catalog

    lines = ["| Kind | Interface | What it protects |", "|---|---|---|"]
    for kind, entry in sorted(catalog.kinds().items()):
        module, _, name = entry["contract"].partition(":")
        lines.append(f"| `{kind}` | `{module}.{name}` | {_cell(entry['resource'])} |")
    lines.append("")
    return "\n".join(lines)


def _catalog() -> str:
    from mas.runtime.machines import catalog

    return catalog.markdown(catalog.catalog())


def _blocks() -> tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...]:
    """Each kind of block and what writes it; the body of a block is the last group but one of its match."""
    return (
        (BLOCK, lambda m: table(load(m.group(2)))),
        (LAYERS, lambda m: layers(m.group(2))),
        (WIRE, lambda m: wire()),
        (CATALOG, lambda m: _catalog()),
        (EXECUTORS, lambda m: executors()),
        (CONTRACT_KINDS, lambda m: contract_kinds()),
        (API_GROUPS, lambda m: api_groups()),
        (CONTRACT_TABLE, lambda m: contract_table()),
    )


def render(text: str) -> str:
    """The document with each marked block rewritten from its spec."""
    for pattern, write in _blocks():
        text = pattern.sub(lambda m, write=write: f"{m.group(1)}{write(m)}{m.group(m.lastindex)}", text)
    return text


def problems(docs: Path | None = None) -> list[str]:
    docs = docs or written.docs_dir()
    if docs is None:
        return []
    out = []
    for name in FILES:
        text = (docs / name).read_text(encoding="utf-8")
        if not any(pattern.search(text) for pattern, _ in _blocks()):
            out.append(f"{name} has no generated block")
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
