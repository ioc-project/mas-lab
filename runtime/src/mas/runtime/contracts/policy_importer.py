#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""PolicyImporter: the contract of a plugin that turns a customer's policy or workflow document into tables.

An importer is an untrusted generator. It reads a document (a mapping) and writes tables, as the mappings a
``machine/v1`` file holds, which the host reads with the loader of a hand-written file and the kit
(``mas-ctl verify --plugin policy_importer NAME``) holds to the same invariants. A construct the importer does not
understand is refused by name (:class:`Unsupported`), never ignored. Running the tables is the host's business, done by
a plugin too: the runtime only offers the scheduler's hooks to the tables it is given.

The module imports nothing of the testkit and nothing of a plugin.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Protocol, runtime_checkable


class Unsupported(ValueError):
    """The document holds a construct this importer does not understand. ``construct`` is its name as written."""

    def __init__(self, construct: str, where: str, why: str = "is not understood by this importer") -> None:
        super().__init__(f"{where}: {construct!r} {why}")
        self.construct = construct


@runtime_checkable
class PolicyImporter(Protocol):
    """Compile a document to tables. It is pure: the same document gives the same tables, and nothing else is read.

    ``EXAMPLES`` are documents it understands, each with ``cases`` that say in words what the tables must answer
    (``{"on": "dp_scheduler.call", "facts": {...}, "answer": "hold"}``; ``""`` is "no table speaks"). ``UNSUPPORTED``
    are documents it must refuse, each with the ``construct`` its error names.

    A table may carry one key that is not ``machine/v1``: ``case``, the name of the argument of a call that tells one
    case of the process from another. The host keeps one instance of the table for each value of it.
    """

    FORMAT: ClassVar[str]
    EXAMPLES: ClassVar[Sequence[Mapping[str, Any]]]
    UNSUPPORTED: ClassVar[Sequence[Mapping[str, Any]]]

    def compile(self, document: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The table mappings of ``document``; ``Unsupported`` for a construct it does not understand."""
