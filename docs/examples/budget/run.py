#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A planner hands a slice of its budget to a researcher, over a signed, negotiated path.

Run it:  python docs/examples/budget/run.py

What happens, in order:

1. The planner's table (``budget.machine.yaml``) and the researcher's are the same file. The planner is funded with 900
   tokens.
2. Before anything travels, the two sides negotiate: the planner offers the name ``budget.slice`` and the algorithm it
   signs with, the researcher accepts the names its table takes. The settled profile is recorded by both.
3. The planner's table gives out a slice of 300; the message leaves with it in the carried bag, sealed (fields, profile,
   recipient, expiry and sender are signed with an in-process HMAC key: ``mas.testkit.mocks.carried_signing``, a test
   signer; a deployment brings its own behind the same ``Signer`` and ``Verifier`` interfaces).
4. The researcher's inbox checks the signature and the identity before its table sees the slice. The same message sent
   twice, or edited on the way, is refused (``carried.untrusted``) and nothing changes.
5. The team's total is 900 before and after: what is held, handed on and spent equals what was funded.

The same envelope runs over A2A: set ``carried_state: true`` on the ``a2a`` link and the peers' ``communication.peers``
entry (``link``, ``signing``) says so for ``mas-ctl verify``; see ``library-ioa/tests/test_a2a_carried_state.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.runtime.boundary.agentcomm.carried import CarriedRefusal, Sender
from mas.runtime.machines import spec
from mas.runtime.machines.carry import Carrier, send_carried
from mas.testkit.mocks.carried_signing import HmacSigner, HmacVerifier

TABLE = Path(__file__).with_name("budget.machine.yaml")
KEY = b"an in-process key, for the example only"


def held(carrier: Carrier) -> int:
    return int(carrier.machine.env(carrier.state)["held"])


async def run() -> dict[str, int | str]:
    machine = spec.load_file(TABLE)
    planner = Carrier(machine, total=900, slice_size=300)
    planner.state = machine.run(planner.state, "fund", machine.params_for(total=900))[0]
    researcher = Carrier(machine, slice=0)

    # the researcher's inbox: one session, its table, and the verifier that knows the planner's key (not a trusted hop)
    inbox = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    inbox.bind("researcher", "s1", lambda text: f"researching: {text}")
    inbox.bind_carrier(
        "researcher",
        researcher,
        verifier=HmacVerifier({"planner-key": ("planner", KEY)}),
        algorithms=("HS256",),
        trusted=False,
    )
    link = LocalAgentComm(lambda *_: "", agent_id="planner", session="s1", inbox_of=lambda _agent: inbox)
    signer = Sender("planner", HmacSigner("planner-key", KEY))

    reply = await send_carried(planner, link, "researcher", "look into it", sender=signer, message_id="m1")
    out: dict[str, int | str] = {"reply": str(reply), "planner": held(planner), "researcher": held(researcher)}

    # the same message again is refused: a message is taken once, and the planner's table is not charged for it
    try:
        await send_carried(planner, link, "researcher", "look into it", sender=signer, message_id="m1")
        out["replay"] = "taken"
    except CarriedRefusal as refused:
        out["replay"] = refused.code
    out["planner_after_replay"] = held(planner)
    out["researcher_after_replay"] = held(researcher)
    out["total"] = held(planner) + held(researcher)
    return out


if __name__ == "__main__":
    for key, value in asyncio.run(run()).items():
        print(f"{key}: {value}")
