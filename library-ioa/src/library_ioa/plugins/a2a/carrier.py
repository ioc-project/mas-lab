#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What A2A carries, for a layer that puts evidence on its messages."""

from __future__ import annotations

from mas.library.standard.lib.stack import Carrier

#: A message text may be wrapped by a scheme; the agent card's extension URIs travel in ``A2A-Extensions``.
A2A_CARRIER = Carrier(
    protocol="a2a",
    text=True,
    sections={"a2a.extensions": "list"},
    carry_keys=frozenset({"a2a.metadata_key", "a2a.data_key", "http.auth_scheme"}),
    extensions_header="a2a-extensions",
    extensions_section="a2a.extensions",
)
