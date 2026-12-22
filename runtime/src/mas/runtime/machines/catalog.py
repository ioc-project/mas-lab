#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The catalog of the machines: what each takes, says and asks for, written from the specs (on demand).

`python -m mas.runtime.machines.catalog [--json]` prints it; nothing here writes a file (`docs/references/executors.md`
holds the table, written by `python -m mas.testkit.machines.docs --write`). For each machine of `spec.NAMES`
and each one the libraries ship (`spec.shipped()`) it lists the inputs (who feeds them: outside, or the answer of an
effect), the words it says, the commands (effects) it asks for
with the executor that serves each and the answers it waits for, and the claims it keeps. The executor of a command is
the group of its name (`groups.EXECUTOR_OF_GROUP`). The output is canonical JSON: keys sorted, no clock, the same
on every host.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from mas.runtime.machines import groups
from mas.runtime.machines.coupling import outputs
from mas.runtime.machines.effects import REGISTRY
from mas.runtime.machines.spec import NAMES, Machine, machine_named, shipped


def executor_of(effect_name: str) -> str:
    """The executor that serves an effect: its group (`net.x` -> E-NET); `` when the group has none named."""
    return groups.EXECUTOR_OF_GROUP.get(effect_name.partition(".")[0], "")


def entry(machine: Machine) -> dict[str, Any]:
    """One machine of the catalog."""
    asked = {local: eff for local, eff, _a in machine.effects}
    commands = []
    for local, name, answers in machine.effects:
        known = REGISTRY.get(name)
        commands.append(
            {
                "name": name,
                "local": local,
                "answers": sorted(answers),
                "executor": executor_of(name),
                "registered": known is not None,
                "outer": bool(known and known.outer),
                "asked_by": sorted({r.input for r in machine.rules if local in r.do}),
            }
        )
    return {
        "name": machine.name,
        "sha256": machine.sha256,
        "inputs": [
            {"name": i.name, "from": asked.get(i.from_effect, "") if i.from_effect else "outside", "answer": i.answer}
            for i in machine.inputs
        ],
        "says": sorted(outputs(machine) - {""}),
        "commands": sorted(commands, key=lambda c: c["name"]),
        "claims": sorted(({"name": p.name, "kind": p.kind} for p in machine.properties), key=lambda c: c["name"]),
    }


def every_name() -> tuple[str, ...]:
    """Every machine there is: the tables of the runtime, then the ones the libraries ship."""
    return (*NAMES, *sorted(set(shipped()) - set(NAMES)))


def catalog(names: tuple[str, ...] | None = None) -> dict[str, Any]:
    """The catalog of `names` (default: every machine of MAS Lab, shipped ones included)."""
    return {"machines": [entry(machine_named(n)) for n in (names or every_name())]}


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def markdown(data: dict[str, Any]) -> str:
    lines = ["| machine | commands (executor) | says | claims |", "|---|---|---|---|"]
    for m in data["machines"]:
        cmds = ", ".join(f"`{c['name']}` ({c['executor'] or 'caller'})" for c in m["commands"]) or "none"
        lines.append(f"| `{m['name']}` | {cmds} | {len(m['says'])} | {len(m['claims'])} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    data = catalog()
    sys.stdout.write(render(data) if "--json" in argv else markdown(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
