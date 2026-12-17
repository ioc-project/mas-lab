#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a protocol carries, said by the protocol itself, so a layer above or below it need not know the protocol."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Carrier:
    """What the link of one protocol can carry for a layer that puts evidence on its messages.

    ``protocol`` names it in an audience (empty: the layer uses the call kind). ``text`` is True when the message
    text may be wrapped by a scheme. ``sections`` are the ``advertise`` sections the protocol carries (name to
    ``"map"`` or ``"list"``), ``carry_keys`` the challenge ``carry`` keys it can carry, ``meta_carried`` True when
    a request field can hold evidence. ``extensions_header`` names the header that lists the advertised
    ``extensions_section`` (empty: none). A link or layer declares ``CARRIER``; with none, a layer asks below.
    """

    protocol: str = ""
    text: bool = False
    sections: Mapping[str, str] = field(default_factory=dict)
    carry_keys: frozenset[str] = frozenset()
    meta_carried: bool = False
    extensions_header: str = ""
    extensions_section: str = ""


NO_CARRIER = Carrier()
