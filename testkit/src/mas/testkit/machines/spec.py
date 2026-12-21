#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The written spec a machine table answers to, read from the documents, and the check that they agree.

A table is only as good as its link to what the project says the machine must do. Each input (or rule) of a table
names the rows of the written spec it implements, as ``document#row``:

* ``kernel-invariants#4``: a row of the table in ``docs/references/kernel-invariants.md`` (the kernel's properties);
* ``activation-state#start``: an event of the activation table in ``docs/design/activation-state.md``;
* ``timer-events#a-timer-is-a-message``: a rule of ``docs/design/timer-events.md`` (the first words of its bold lead);
* ``plugin-apis#spawn-within-budget``: a row of the table "The rows the machines cite" in
  ``docs/references/plugin-apis.md`` (the state behind the ``children`` and ``identity`` APIs).

:func:`problems` fails in three cases: a table names a row the document does not have (the document moved or the
table is stale), a rule names no row (a behaviour nobody wrote down), or a row of a document that is about a machine
is named by no table and has no reason in :data:`NOT_A_MACHINE_ROW` (a documented behaviour the table does not
check). The reasons are data: a row can leave the list only by being cited.
"""

from __future__ import annotations

import re
from pathlib import Path

from mas.testkit.machines import model

DOCS = {
    "kernel-invariants": "references/kernel-invariants.md",
    "activation-state": "design/activation-state.md",
    "timer-events": "design/timer-events.md",
    "plugin-apis": "references/plugin-apis.md",
}

#: Rows no table cites, with why: a property that is not about the order of events, or that waits for the table to
#: grow. A row written here that a table later cites is reported, so the list cannot go stale.
NOT_A_MACHINE_ROW: dict[str, str] = {
    "kernel-invariants#3": (
        "an ingress retry targets its call: needs the ids of calls, not a phase; a claim of kernel.yaml"
        " (a_retry_is_bound_to_the_call_that_failed), checked when the table loads, and the kernel tests"
    ),
    "kernel-invariants#9": (
        "who writes the state: a code property, checked by test_kernel_invariants (no writer outside the kernel)"
    ),
    "kernel-invariants#11": "a turn reads its own results: data of the turn, not its phase",
    "kernel-invariants#13": (
        "a blacklist is per tool: data of the governance state; the claims of kernel.yaml state it"
        " (the fact `listed` and the rows of egress and verdict), checked when the table loads"
    ),
    "kernel-invariants#15": "an egress RETRY is driven: governance retry, a bounded loop inside one step",
    "kernel-invariants#16": "intent hygiene: fields of an intent, not a phase",
    "kernel-invariants#17": "one interruptible task per session: the in-flight store",
    "kernel-invariants#19": "a governance plugin keeps its contract: GV-* kit",
    "kernel-invariants#20": "the chain keeps a deny: governance chain, GV-* kit",
    "kernel-invariants#21": "a call keeps its id: ids are not in the table",
    "kernel-invariants#24": "a result is bound to its call: ids",
    "kernel-invariants#26": "a bare approval: names no request; ids",
    "kernel-invariants#28": "the driver and a pause do not race: a threading property of the driver",
    "kernel-invariants#29": "older checkpoints are migrated: serialisation",
    "kernel-invariants#30": "a result row says what it is: ledger rows",
    "kernel-invariants#31": "a batch with every call denied goes back to the pattern: needs batches (the batch inputs)",
    "kernel-invariants#32": "the dispatch ceiling: a counter the table does not have",
    "kernel-invariants#37": (
        "an input is applied or refused, never lost: the refusal of an input to a paused or aborted run, held by RC-14,"
        " the kernel tests and docs/references/run-lifecycle.md; the tables have no pause or abort input yet"
    ),
    "kernel-invariants#38": (
        "every row that fires is observed: a property of the carrier of the tables, not a phase;"
        " proved over the cassette scenarios and every pattern by runtime/tests/test_kernel_proofs.py"
    ),
    "kernel-invariants#39": (
        "every call is judged before it is sent: a property of the code that builds the calls, not a phase;"
        " proved by runtime/tests/test_kernel_proofs.py"
    ),
    "kernel-invariants#40": (
        "every arrival is served: a property of the kernel over its tables in every state, not a row;"
        " proved by runtime/tests/test_kernel_arrivals_and_secrets.py"
    ),
    "kernel-invariants#41": (
        "a secret stays out: data of a call, not a phase; proved by runtime/tests/test_kernel_arrivals_and_secrets.py"
    ),
    "kernel-invariants#44": "a human terminate stops the session whatever is held: a row of kernel.yaml, not a machine",
    "kernel-invariants#45": "a failed governance stays failed: a row of peers.yaml, not of a machine",
    "timer-events#the-kernel-reads-no-clock": (
        "the kernel has no clock: absence of an input; the table says what happens when due"
    ),
    "timer-events#a-pending-timer-keeps-the-inbox": (
        "the run waits for a timer: the drain of a run, not a timer transition"
    ),
    "timer-events#only-an-agent-whose-receive-api": (
        "a timer needs a receive API that starts a turn: checked by validate"
    ),
    "timer-events#a-pattern-that-arms-timers-says": "a card says what it needs: checked by validate",
}


def docs_dir() -> Path | None:
    """``docs/`` of the checkout the kit runs from (None when it runs from an installed package without them)."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "docs" / "references" / "kernel-invariants.md").is_file():
            return parent / "docs"
    return None


def _slug(text: str, words: int = 6) -> str:
    return "-".join(re.sub(r"[^a-z0-9 ]", "", text.lower()).split()[:words])


def rows(docs: Path | None = None) -> dict[str, str]:
    """Every row of the written spec: its name and its first words."""
    docs = docs or docs_dir()
    if docs is None:
        return {}
    out: dict[str, str] = {}
    text = (docs / DOCS["kernel-invariants"]).read_text(encoding="utf-8")
    for m in re.finditer(r"^\| (\d+) \| \*\*([^*]+?)\.?\*\*", text, re.M):
        out[f"kernel-invariants#{m.group(1)}"] = m.group(2)
    text = (docs / DOCS["activation-state"]).read_text(encoding="utf-8")
    table = text.split("## The machine as a Mealy machine", 1)[-1]
    for m in re.finditer(r"^\| `(\w+)` \|", table, re.M):
        out[f"activation-state#{m.group(1)}"] = f"event {m.group(1)}"
    text = (docs / DOCS["timer-events"]).read_text(encoding="utf-8")
    rules = text.split("## The rules", 1)[-1].split("\n## ", 1)[0]
    for m in re.finditer(r"^- \*\*([^*]+?)\.?\*\*", rules, re.M):
        out[f"timer-events#{_slug(m.group(1))}"] = m.group(1)
    text = (docs / DOCS["plugin-apis"]).read_text(encoding="utf-8")
    cites = text.split("## The rows the machines cite", 1)[-1].split("\n## ", 1)[0]
    for m in re.finditer(r"^\| `([a-z0-9-]+)` \| (.+?) \|$", cites, re.M):
        out[f"plugin-apis#{m.group(1)}"] = m.group(2)
    return out


def cited(machines: list[model.Machine]) -> dict[str, list[str]]:
    """The rows each machine cites, by row."""
    out: dict[str, list[str]] = {}
    for m in machines:
        for r in m.rules:
            for row in m.cites(r):
                out.setdefault(row, [])
                if m.name not in out[row]:
                    out[row].append(m.name)
    return out


def problems(machines: list[model.Machine], docs: Path | None = None) -> list[str]:
    """What is wrong between the tables and the documents: empty when each says what the other checks."""
    known = rows(docs)
    if not known:
        return []
    out: list[str] = []
    named = cited(machines)
    for row, by in sorted(named.items()):
        if row not in known:
            out.append(f"{', '.join(by)} cites {row}, which no document has")
    for m in machines:
        for r in m.rules:
            if not m.cites(r):
                out.append(f"{m.name}: the rule for {r.input} when {r.guard} cites no row of the written spec")
    for row in sorted(known):
        if row in NOT_A_MACHINE_ROW and row in named:
            out.append(
                f"{row} is cited by {', '.join(named[row])} but is listed as not a machine row: drop it from the list"
            )
        elif row not in NOT_A_MACHINE_ROW and row not in named:
            out.append(f"{row} ({known[row]}) is cited by no table and has no reason to be left out")
    for row in NOT_A_MACHINE_ROW:
        if row not in known:
            out.append(f"{row} is listed as left out, but no document has it")
    return out
