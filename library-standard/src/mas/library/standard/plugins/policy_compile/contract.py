#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract of a ``policy_compiler`` plugin: a team-level policy as the files of every agent.

A policy compiler reads one document that speaks of the whole team (who may delegate or send to whom, in what order
the work goes, which steps need an approval, how the budget is split) and writes, for each agent, the ``machine/v1``
tables it runs, the ``carries:`` that join them across agents, and the ``communication.peers`` it may send to.

It is an untrusted generator, like a policy importer: what it writes is read by the runtime's own loader and held to
the checks of a hand-written table, and the team it writes is held to the whole-team checks of ``mas-ctl verify --mas``
(the kit: ``mas-ctl verify --plugin policy_compiler team``). A construct it does not understand is refused by name.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Protocol, runtime_checkable


@runtime_checkable
class PolicyCompiler(Protocol):
    """Compile a team policy to files. It is pure and deterministic: the same document gives the same bytes.

    ``EXAMPLES`` are documents it understands, each with the ``team`` the compiled output must have (``agents``, the
    ``peers`` each may send to and the ``budget`` slices, ``steps`` in order). ``UNSUPPORTED`` are documents it must
    refuse, each with the ``construct`` its error names.
    """

    FORMAT: ClassVar[str]
    EXAMPLES: ClassVar[Sequence[Mapping[str, Any]]]
    UNSUPPORTED: ClassVar[Sequence[Mapping[str, Any]]]

    def compile(self, document: Mapping[str, Any]) -> dict[str, str]:
        """``{relative path: text}`` of the compiled team; ``Unsupported`` for a construct it does not understand."""
