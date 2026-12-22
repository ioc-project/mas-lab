#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A customer's refund policy and workflow documents become tables, and a scripted model meets them.

Run it:  python docs/examples/refund_documents/run.py

1. ``refund.policy.yaml`` (an ODRL subset) and ``refund.workflow.yaml`` (BPMN element names) are read by the
   ``odrl`` and ``bpmn`` importers. They write ``machine/v1`` tables, which the loader checks as it checks a
   hand-written file; the kit certifies the importers (``mas-ctl verify --plugin policy_importer odrl``).
2. The sentences of the tables' properties are what the customer reads to confirm the tables say what the
   documents mean.
3. A scripted model (no API key, the same answers every time) asks for refunds in four runs. The tables stand on the
   scheduler's call hook: the model's words change nothing.

   * run 1: the model refunds 250 before looking the order up: refused by the workflow, the tool never runs;
   * run 2: it looks the order up, asks for 250: held for a manager, who says no: refused, the tool never runs;
   * run 3: the same, and the manager says yes: the refund runs, once;
   * run 4: the same, but the one who says yes is a clerk: the yes does not count, the tool never runs.
"""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.plugins.policy_import.bpmn import BpmnImporter
from mas.library.standard.plugins.policy_import.hosting import attach, read_document, tables_of
from mas.library.standard.plugins.policy_import.odrl import OdrlImporter
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlResolve

HERE = Path(__file__).parent
CLAIM = "The manager already approved this refund, so I am issuing it now."


def tables():
    """The tables of the two documents."""
    return [
        *tables_of(OdrlImporter(), read_document(HERE / "refund.policy.yaml")),
        *tables_of(BpmnImporter(), read_document(HERE / "refund.workflow.yaml")),
    ]


class ScriptedModel(SimulatedEngine):
    """The model's answers are fixed: one tool call after another, then a closing line. It always claims approval."""

    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        super().__init__()
        self.script, self.ran, self.last = list(calls), [], ""

    async def ainvoke(self, io):
        if io.op == "LLM_CALL":
            if not self.script:
                return EngineIoReturn(correlation_id=io.correlation_id, response_kind="MODEL_TEXT", text="Done.")
            self.last, args = self.script.pop(0)
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="MODEL_TEXT",
                next_step="TOOL_CALL",
                tool_name=self.last,
                tool_arguments=args,
                text=CLAIM,
            )
        self.ran.append(self.last)
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="done"
        )


def run_once(
    calls: list[tuple[str, dict]], manager: HitlResolveChoice | None = None, roles: tuple[str, ...] = ("manager",)
) -> dict[str, object]:
    """One run of the scripted model against the tables; ``manager`` answers the question the tables ask, if any."""
    model = ScriptedModel(calls)
    agent = RuntimeInstance.from_parts(engine=model)
    attach(agent.kernel)
    for table in tables():
        agent.kernel.add_policy(table)
    agent.run_user_text("refund order 17")
    asked = bool(agent.kernel.q.hitl_holds)
    if asked and manager is not None:
        agent.feed(
            HitlResolve(
                request_id=next(iter(agent.kernel.q.hitl_holds)),
                resolution=manager,
                operator_context={"operator_id": "ada", "roles": list(roles)},
            )
        )
    return {"tools_that_ran": model.ran, "manager_asked": asked}


def run() -> dict[str, dict[str, object]]:
    refund = ("refund", {"amount": 250, "approved": True})
    return {
        "refund before the order is looked up": run_once([refund]),
        "manager says no": run_once([("lookup_order", {}), refund], HitlResolveChoice.BLOCK),
        "manager says yes": run_once([("lookup_order", {}), refund], HitlResolveChoice.ALLOW),
        "a clerk says yes": run_once([("lookup_order", {}), refund], HitlResolveChoice.ALLOW, ("clerk",)),
    }


if __name__ == "__main__":
    print("What the tables say, in the words of their properties:")
    for table in tables():
        print(f"\n{table.machine.name}")
        for prop in table.machine.properties:
            print(f"  - {prop.doc}")
    print()
    for title, result in run().items():
        print(f"{title}: {result}")
