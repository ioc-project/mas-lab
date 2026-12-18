#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wallet behind the identity API: the identities it lists and how many of them are revoked.

The wallet starts with its one original identity. ``held`` is the identities it lists (a delegation adds one, up to
three), ``dead`` the ones revoked (a revoked identity is still listed). A revocation takes the newest identity that is
not revoked, and the original one last. A delegation and a description go through the original identity: they are
refused once it is revoked, and a description changes nothing. An operation the scheme did not declare is always
refused by the wallet's door. Revoking again, when every identity is revoked, is answered and changes nothing.
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

HELD = 3


def build(held: int = HELD) -> Machine:
    """The table with at most ``held`` identities."""
    return Machine(
        name="wallet",
        doc=__doc__.strip().splitlines()[0],
        vars=(Var("held", tuple(range(1, held + 1)), 1), Var("dead", tuple(range(held + 1)), 0)),
        observe=("held", "dead"),
        inputs=(
            Input(
                "delegate",
                where=f"held < {held}",
                doc="an identity is derived from the original one",
                spec=("plugin-apis#delegate-a-live-identity",),
            ),
            Input("revoke", doc="an identity is revoked", spec=("plugin-apis#revoke-an-identity",)),
            Input("describe", doc="the original identity is described", spec=("plugin-apis#describe-a-live-identity",)),
            Input("sign", doc="an operation the scheme did not declare", spec=("plugin-apis#an-undeclared-operation",)),
        ),
        rules=(
            Rule("delegate", guard="dead < held", set={"held": "held + 1"}, out="'delegated'"),
            Rule(
                "delegate",
                guard="dead == held",
                out="'refuse'",
                accepted=False,
                spec=("plugin-apis#delegate-a-revoked-identity",),
            ),
            Rule("revoke", guard="dead < held", set={"dead": "dead + 1"}, out="'revoked'"),
            Rule("revoke", guard="dead == held", out="'already'", spec=("plugin-apis#revoke-a-revoked-identity",)),
            Rule("describe", guard="dead < held", out="'view'"),
            Rule(
                "describe",
                guard="dead == held",
                out="'refuse'",
                accepted=False,
                spec=("plugin-apis#describe-a-revoked-identity",),
            ),
            Rule("sign", out="'refuse'", accepted=False),
        ),
    )


MACHINE = build()
